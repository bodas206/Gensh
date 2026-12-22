package com.gensh.app;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.PictureInPictureParams;
import android.content.ActivityNotFoundException;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.content.res.Configuration;
import android.graphics.Color;
import android.graphics.Insets;
import android.graphics.drawable.GradientDrawable;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.util.Rational;
import android.view.KeyEvent;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowInsets;
import android.view.WindowInsetsController;
import android.view.WindowManager;
import android.webkit.JavascriptInterface;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;
import android.widget.Toast;

import java.io.BufferedReader;
import java.io.InputStreamReader;

public class MainActivity extends Activity {
    static final String DEFAULT_HOME = "http://127.0.0.1:8770/";
    static final int VERSION_CODE = 5;
    static final String VERSION_NAME = "1.4";
    static volatile boolean foreground = false;
    String home = DEFAULT_HOME;
    String homeHost = "127.0.0.1";
    WebView web;
    FrameLayout root;
    FrameLayout holder;
    View customView;
    WebChromeClient.CustomViewCallback customCallback;
    long lastBack = 0L;
    volatile boolean playing = false;
    volatile float topInsetDp = 0f;
    static final String CHANNEL = "gensh_updates";

    private String readHome() {
        try (BufferedReader br = new BufferedReader(new InputStreamReader(getAssets().open("server.txt"), "UTF-8"))) {
            String line = br.readLine();
            if (line != null) {
                line = line.replace("\uFEFF", "").trim();
                if (line.startsWith("http://") || line.startsWith("https://")) return line.endsWith("/") ? line : line + "/";
            }
        } catch (Exception ignored) {
        }
        return DEFAULT_HOME;
    }

    private boolean isAppHost(String host) {
        if (host == null) return false;
        return host.equals(homeHost) || host.equals("127.0.0.1") || host.equals("localhost");
    }

    public class Bridge {
        @JavascriptInterface
        public void notify(String title, String body) { showNotification(title, body); }

        @JavascriptInterface
        public void pip() {
            runOnUiThread(new Runnable() { public void run() { enterPip(); } });
        }

        @JavascriptInterface
        public void setPlaying(final boolean on) {
            runOnUiThread(new Runnable() { public void run() { playing = on; } });
        }

        @JavascriptInterface
        public String baseUrl() { return home; }

        @JavascriptInterface
        public int appVersion() { return VERSION_CODE; }

        @JavascriptInterface
        public float topInset() { return topInsetDp; }

        @JavascriptInterface
        public void openExternal(String url) {
            if (url == null || !(url.startsWith("http://") || url.startsWith("https://"))) return;
            try {
                startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(url)));
            } catch (ActivityNotFoundException ignored) {
            }
        }

        @JavascriptInterface
        public void toast(String msg) {
            final String m = msg;
            runOnUiThread(new Runnable() { public void run() { Toast.makeText(MainActivity.this, m, Toast.LENGTH_SHORT).show(); } });
        }

        @JavascriptInterface
        public void installUpdate(final String url) {
            if (url == null || !(url.startsWith("http://") || url.startsWith("https://"))) return;
            runOnUiThread(new Runnable() {
                public void run() {
                    UpdateInstaller.start(MainActivity.this, url);
                    Toast.makeText(MainActivity.this, "جاري تحميل التحديث…", Toast.LENGTH_SHORT).show();
                }
            });
        }

        @JavascriptInterface
        public void syncSeen(double ts) {
            try {
                getSharedPreferences(GenshNotify.PREFS, MODE_PRIVATE).edit()
                        .putLong(GenshNotify.KEY_SEEN, (long) ts).apply();
            } catch (Exception ignored) {}
        }

        @JavascriptInterface
        public void schedulePolls() {
            try { PollReceiver.schedule(MainActivity.this); } catch (Exception ignored) {}
        }
    }

    void showNotification(String title, String body) {
        GenshNotify.post(this, (int) (System.currentTimeMillis() & 0xFFFF), title, body, null);
    }

    @SuppressLint("SetJavaScriptEnabled")
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        home = readHome();
        try { homeHost = Uri.parse(home).getHost(); } catch (Exception e) { homeHost = "127.0.0.1"; }
        // background poller shares the same server base + read baseline as the web UI
        try {
            getSharedPreferences(GenshNotify.PREFS, MODE_PRIVATE).edit().putString("base", home).apply();
            PollReceiver.schedule(this);
            GenshNotify.ensureChannel(this);
        } catch (Exception ignored) {}
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        // edge-to-edge: let the web theme flow behind the status bar
        try {
            getWindow().setStatusBarColor(Color.TRANSPARENT);
            getWindow().setNavigationBarColor(Color.TRANSPARENT);
            if (Build.VERSION.SDK_INT >= 29) {
                getWindow().setNavigationBarContrastEnforced(false);
                getWindow().setStatusBarContrastEnforced(false);
            }
            if (Build.VERSION.SDK_INT >= 30) {
                getWindow().setDecorFitsSystemWindows(false);
                WindowInsetsController ic = getWindow().getInsetsController();
                if (ic != null) {
                    ic.setSystemBarsAppearance(0,
                            WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS
                                    | WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS);
                }
            } else {
                getWindow().getDecorView().setSystemUiVisibility(View.SYSTEM_UI_FLAG_LAYOUT_STABLE
                        | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN);
            }
        } catch (Exception ignored) {
        }
        if (Build.VERSION.SDK_INT >= 33) {
            try {
                if (checkSelfPermission("android.permission.POST_NOTIFICATIONS") != PackageManager.PERMISSION_GRANTED) {
                    requestPermissions(new String[]{"android.permission.POST_NOTIFICATIONS"}, 7);
                }
            } catch (Exception ignored) {
            }
        }
        GradientDrawable rootBg = new GradientDrawable(GradientDrawable.Orientation.TOP_BOTTOM,
                new int[]{Color.rgb(11, 33, 22), Color.rgb(5, 16, 10), Color.rgb(1, 3, 2), Color.BLACK});
        root = new FrameLayout(this);
        root.setBackground(rootBg);
        holder = new FrameLayout(this);
        holder.setBackgroundColor(Color.TRANSPARENT);
        web = new WebView(this);
        web.setBackgroundColor(Color.TRANSPARENT);
        web.setOverScrollMode(View.OVER_SCROLL_NEVER);
        web.setVerticalScrollBarEnabled(false);
        web.setHorizontalScrollBarEnabled(false);
        holder.addView(web, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        root.addView(holder, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        // targetSdk 35 draws edge-to-edge: keep the web UI clear of status/nav bars
        // The web painter extends behind the status bar; JS gets the inset via Android.topInset().
        // Bottom stays padded so the dock never sits under the gesture bar.
        final float density = getResources().getDisplayMetrics().density;
        root.setOnApplyWindowInsetsListener(new View.OnApplyWindowInsetsListener() {
            @Override
            public WindowInsets onApplyWindowInsets(View v, WindowInsets insets) {
                if (customView != null || isInPip()) {
                    topInsetDp = 0f;
                    holder.setPadding(0, 0, 0, 0);
                } else if (Build.VERSION.SDK_INT >= 30) {
                    Insets b = insets.getInsets(WindowInsets.Type.systemBars()
                            | WindowInsets.Type.displayCutout());
                    topInsetDp = b.top / density;
                    holder.setPadding(b.left, 0, b.right, b.bottom);
                } else {
                    topInsetDp = insets.getSystemWindowInsetTop() / density;
                    holder.setPadding(insets.getSystemWindowInsetLeft(), 0,
                            insets.getSystemWindowInsetRight(), insets.getSystemWindowInsetBottom());
                }
                if (web != null) {
                    web.post(new Runnable() {
                        public void run() {
                            try { web.evaluateJavascript("window.__applyInsets&&window.__applyInsets()", null); } catch (Exception ignored) {}
                        }
                    });
                }
                return insets;
            }
        });
        setContentView(root);

        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setDatabaseEnabled(true);
        s.setMediaPlaybackRequiresUserGesture(false);
        s.setLoadWithOverviewMode(true);
        s.setUseWideViewPort(true);
        s.setAllowFileAccess(true);
        s.setAllowContentAccess(true);
        s.setMixedContentMode(WebSettings.MIXED_CONTENT_ALWAYS_ALLOW);
        s.setCacheMode(WebSettings.LOAD_DEFAULT);
        s.setSupportMultipleWindows(false);
        s.setJavaScriptCanOpenWindowsAutomatically(true);
        s.setLoadsImagesAutomatically(true);
        s.setTextZoom(100);
        s.setBuiltInZoomControls(false);
        s.setDisplayZoomControls(false);
        s.setSupportZoom(false);
        try { s.setOffscreenPreRaster(true); } catch (Exception ignored) {}
        s.setUserAgentString(s.getUserAgentString() + " GenshApp/" + VERSION_NAME);

        web.addJavascriptInterface(new Bridge(), "Android");

        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri u = request.getUrl();
                if (isAppHost(u.getHost())) return false;
                try {
                    startActivity(new Intent(Intent.ACTION_VIEW, u));
                } catch (ActivityNotFoundException ignored) {
                }
                return true;
            }
        });

        web.setWebChromeClient(new WebChromeClient() {
            @Override
            public void onShowCustomView(View view, CustomViewCallback callback) {
                if (customView != null) {
                    callback.onCustomViewHidden();
                    return;
                }
                customView = view;
                customCallback = callback;
                FrameLayout.LayoutParams lp = new FrameLayout.LayoutParams(
                        ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT);
                root.addView(view, lp);
                web.setVisibility(View.GONE);
                holder.setPadding(0, 0, 0, 0);
                getWindow().addFlags(WindowManager.LayoutParams.FLAG_FULLSCREEN);
                hideSystemBars();
            }

            @Override
            public void onHideCustomView() {
                if (customView == null) return;
                root.removeView(customView);
                customView = null;
                web.setVisibility(View.VISIBLE);
                getWindow().clearFlags(WindowManager.LayoutParams.FLAG_FULLSCREEN);
                showSystemBars();
                root.requestApplyInsets();
                if (customCallback != null) {
                    customCallback.onCustomViewHidden();
                    customCallback = null;
                }
            }
        });

        if (savedInstanceState == null) {
            web.loadUrl(home);
        } else {
            web.restoreState(savedInstanceState);
        }
    }

    boolean isInPip() {
        try { return Build.VERSION.SDK_INT >= 24 && isInPictureInPictureMode(); } catch (Exception e) { return false; }
    }

    void enterPip() {
        if (Build.VERSION.SDK_INT < 26) return;
        try {
            PictureInPictureParams.Builder b = new PictureInPictureParams.Builder()
                    .setAspectRatio(new Rational(16, 9));
            enterPictureInPictureMode(b.build());
        } catch (Exception ignored) {
        }
    }

    @Override
    public void onUserLeaveHint() {
        super.onUserLeaveHint();
        if (playing && Build.VERSION.SDK_INT >= 26 && !isInPictureInPictureMode()) {
            enterPip();
        }
    }

    @Override
    public void onPictureInPictureModeChanged(boolean inPip, Configuration cfg) {
        super.onPictureInPictureModeChanged(inPip, cfg);
        if (Build.VERSION.SDK_INT >= 26) {
            if (inPip) {
                holder.setPadding(0, 0, 0, 0);
            } else {
                root.requestApplyInsets();
                if (playing) hideSystemBars();
            }
        }
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
    }

    void hideSystemBars() {
        getWindow().getDecorView().setSystemUiVisibility(
                View.SYSTEM_UI_FLAG_FULLSCREEN | View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
                        | View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN
                        | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION);
    }

    void showSystemBars() {
        getWindow().getDecorView().setSystemUiVisibility(View.SYSTEM_UI_FLAG_VISIBLE);
    }

    @Override
    protected void onSaveInstanceState(Bundle outState) {
        super.onSaveInstanceState(outState);
        web.saveState(outState);
    }

    @Override
    public boolean onKeyDown(int keyCode, KeyEvent event) {
        if (keyCode == KeyEvent.KEYCODE_BACK) {
            if (customView != null) {
                web.getWebChromeClient().onHideCustomView();
                return true;
            }
            // Let the web app handle back first (unlock screen, close player, clear search).
            web.evaluateJavascript("(function(){try{return (window.GenshBack&&window.GenshBack())?'1':'0';}catch(e){return '0';}})()",
                    new android.webkit.ValueCallback<String>() {
                        @Override
                        public void onReceiveValue(String v) {
                            if (v != null && v.contains("1")) return;
                            if (web.canGoBack()) { web.goBack(); return; }
                            long now = System.currentTimeMillis();
                            if (now - lastBack < 2200) {
                                finish();
                            } else {
                                lastBack = now;
                                Toast.makeText(MainActivity.this, "اضغط رجوع مرة أخرى للخروج", Toast.LENGTH_SHORT).show();
                            }
                        }
                    });
            return true;
        }
        return super.onKeyDown(keyCode, event);
    }

    @Override
    protected void onResume() {
        super.onResume();
        foreground = true;
        try { PollReceiver.schedule(this); } catch (Exception ignored) {}
    }

    @Override
    protected void onPause() {
        foreground = false;
        super.onPause();
    }

    @Override
    public void onWindowFocusChanged(boolean hasFocus) {
        super.onWindowFocusChanged(hasFocus);
        if (hasFocus && customView != null) hideSystemBars();
    }

    @Override
    protected void onDestroy() {
        if (web != null) {
            try { root.removeView(web); } catch (Exception ignored) {}
            web.destroy();
        }
        super.onDestroy();
    }
}
