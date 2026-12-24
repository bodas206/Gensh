package com.gensh.app

import android.annotation.SuppressLint
import android.app.PictureInPictureParams
import android.content.ActivityNotFoundException
import android.content.Intent
import android.content.pm.PackageManager
import android.content.res.Configuration
import android.graphics.Color
import android.graphics.Insets
import android.graphics.drawable.GradientDrawable
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.util.Rational
import android.view.KeyEvent
import android.view.View
import android.view.ViewGroup
import android.view.WindowInsets
import android.view.WindowInsetsController
import android.view.WindowManager
import android.webkit.JavascriptInterface
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.FrameLayout
import android.widget.Toast
import androidx.activity.OnBackPressedCallback
import androidx.appcompat.app.AppCompatActivity
import java.io.BufferedReader
import java.io.InputStreamReader

class MainActivity : AppCompatActivity() {
    companion object {
        const val DEFAULT_HOME = "https://gensh-tv.vercel.app/"
        @Volatile var foreground = false
    }

    var home: String = DEFAULT_HOME
    var homeHost: String = "127.0.0.1"
    lateinit var web: WebView
    lateinit var root: FrameLayout
    lateinit var holder: FrameLayout
    var customView: View? = null
    var customCallback: WebChromeClient.CustomViewCallback? = null
    var lastBack = 0L
    @Volatile var playing = false
    @Volatile var topInsetDp = 0f

    private val versionCode: Long by lazy {
        try {
            val pm = packageManager
            val info = if (Build.VERSION.SDK_INT >= 28) pm.getPackageInfo(packageName, 0).longVersionCode
            else @Suppress("DEPRECATION") pm.getPackageInfo(packageName, 0).versionCode.toLong()
            info
        } catch (_: Exception) {
            0L
        }
    }

    private val versionName: String by lazy {
        try {
            packageManager.getPackageInfo(packageName, 0).versionName ?: ""
        } catch (_: Exception) {
            ""
        }
    }

    private fun readHome(): String {
        try {
            assets.open("server.txt").use { input ->
                BufferedReader(InputStreamReader(input, "UTF-8")).readLine()?.let { raw ->
                    val line = raw.replace("\uFEFF", "").trim()
                    if (line.startsWith("http://") || line.startsWith("https://")) {
                        return if (line.endsWith("/")) line else "$line/"
                    }
                }
            }
        } catch (_: Exception) {
        }
        return DEFAULT_HOME
    }

    private fun isAppHost(host: String?): Boolean =
        host != null && (host == homeHost || host == "127.0.0.1" || host == "localhost")

    inner class Bridge {
        @JavascriptInterface
        fun notify(title: String?, body: String?) {
            GenshNotify.post(this@MainActivity, (System.currentTimeMillis() and 0xFFFF).toInt(), title, body)
        }

        @JavascriptInterface
        fun pip() {
            runOnUiThread { enterPip() }
        }

        @JavascriptInterface
        fun setPlaying(on: Boolean) {
            runOnUiThread { playing = on }
        }

        @JavascriptInterface
        fun baseUrl(): String = home

        @JavascriptInterface
        fun appVersion(): Long = versionCode

        @JavascriptInterface
        fun appVersionName(): String = versionName

        @JavascriptInterface
        fun topInset(): Float = topInsetDp

        @JavascriptInterface
        fun openExternal(url: String?) {
            if (url == null || !(url.startsWith("http://") || url.startsWith("https://"))) return
            try {
                startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)))
            } catch (_: ActivityNotFoundException) {
            } catch (_: Exception) {
            }
        }

        @JavascriptInterface
        fun toast(msg: String?) {
            runOnUiThread { Toast.makeText(this@MainActivity, msg ?: "", Toast.LENGTH_SHORT).show() }
        }

        @JavascriptInterface
        fun installUpdate(url: String?) {
            if (url == null || !(url.startsWith("http://") || url.startsWith("https://"))) return
            runOnUiThread {
                UpdateInstaller.start(this@MainActivity, url)
                Toast.makeText(this@MainActivity, "جاري تحميل التحديث…", Toast.LENGTH_SHORT).show()
            }
        }

        @JavascriptInterface
        fun syncSeen(ts: Double) {
            try {
                getSharedPreferences(GenshNotify.PREFS, MODE_PRIVATE).edit()
                    .putLong(GenshNotify.KEY_SEEN, ts.toLong()).apply()
            } catch (_: Exception) {
            }
        }

        @JavascriptInterface
        fun schedulePolls() {
            try {
                PollReceiver.schedule(this@MainActivity)
            } catch (_: Exception) {
            }
        }
    }

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        home = readHome()
        homeHost = try {
            Uri.parse(home).host ?: "127.0.0.1"
        } catch (_: Exception) {
            "127.0.0.1"
        }
        try {
            getSharedPreferences(GenshNotify.PREFS, MODE_PRIVATE).edit().putString("base", home).apply()
            PollReceiver.schedule(this)
            GenshNotify.ensureChannel(this)
        } catch (_: Exception) {
        }
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        setupEdgeToEdge()
        askNotificationPermission()

        root = FrameLayout(this).apply {
            background = GradientDrawable(
                GradientDrawable.Orientation.TOP_BOTTOM,
                intArrayOf(Color.rgb(20, 16, 58), Color.rgb(10, 8, 36), Color.rgb(7, 6, 26))
            )
        }
        holder = FrameLayout(this).apply { setBackgroundColor(Color.TRANSPARENT) }
        web = WebView(this).apply {
            setBackgroundColor(Color.TRANSPARENT)
            overScrollMode = View.OVER_SCROLL_NEVER
            isVerticalScrollBarEnabled = false
            isHorizontalScrollBarEnabled = false
        }
        holder.addView(web, FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT))
        root.addView(holder, FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT))
        val density = resources.displayMetrics.density
        root.setOnApplyWindowInsetsListener { _, insets ->
            if (customView != null || isInPip()) {
                topInsetDp = 0f
                holder.setPadding(0, 0, 0, 0)
            } else if (Build.VERSION.SDK_INT >= 30) {
                val b: Insets = insets.getInsets(WindowInsets.Type.systemBars() or WindowInsets.Type.displayCutout())
                topInsetDp = b.top / density
                holder.setPadding(b.left, 0, b.right, b.bottom)
            } else {
                @Suppress("DEPRECATION")
                topInsetDp = insets.systemWindowInsetTop / density
                @Suppress("DEPRECATION")
                holder.setPadding(insets.systemWindowInsetLeft, 0, insets.systemWindowInsetRight, insets.systemWindowInsetBottom)
            }
            web.post {
                try {
                    web.evaluateJavascript("window.__applyInsets&&window.__applyInsets()", null)
                } catch (_: Exception) {
                }
            }
            insets
        }
        setContentView(root)

        val s = web.settings
        s.javaScriptEnabled = true
        s.domStorageEnabled = true
        s.databaseEnabled = true
        s.mediaPlaybackRequiresUserGesture = false
        s.loadWithOverviewMode = true
        s.useWideViewPort = true
        s.allowFileAccess = true
        s.allowContentAccess = true
        s.mixedContentMode = WebSettings.MIXED_CONTENT_ALWAYS_ALLOW
        s.cacheMode = WebSettings.LOAD_DEFAULT
        s.setSupportMultipleWindows(false)
        s.javaScriptCanOpenWindowsAutomatically = true
        s.loadsImagesAutomatically = true
        s.textZoom = 100
        s.builtInZoomControls = false
        s.displayZoomControls = false
        s.setSupportZoom(false)
        try {
            s.setOffscreenPreRaster(true)
        } catch (_: Exception) {
        }
        s.userAgentString = s.userAgentString + " GenshApp/" + versionName

        web.addJavascriptInterface(Bridge(), "Android")

        web.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
                val u = request.url
                if (isAppHost(u.host)) return false
                try {
                    startActivity(Intent(Intent.ACTION_VIEW, u))
                } catch (_: ActivityNotFoundException) {
                } catch (_: Exception) {
                }
                return true
            }
        }

        web.webChromeClient = object : WebChromeClient() {
            override fun onShowCustomView(view: View, callback: CustomViewCallback) {
                if (customView != null) {
                    callback.onCustomViewHidden()
                    return
                }
                customView = view
                customCallback = callback
                root.addView(view, FrameLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT))
                web.visibility = View.GONE
                holder.setPadding(0, 0, 0, 0)
                window.addFlags(WindowManager.LayoutParams.FLAG_FULLSCREEN)
                hideSystemBars()
            }

            override fun onHideCustomView() {
                val cv = customView ?: return
                root.removeView(cv)
                customView = null
                web.visibility = View.VISIBLE
                window.clearFlags(WindowManager.LayoutParams.FLAG_FULLSCREEN)
                showSystemBars()
                root.requestApplyInsets()
                customCallback?.onCustomViewHidden()
                customCallback = null
            }
        }

        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                if (customView != null) {
                    web.webChromeClient?.onHideCustomView()
                    return
                }
                // Let the web app handle back first (unlock screen, close player, clear search).
                web.evaluateJavascript(
                    "(function(){try{return (window.GenshBack&&window.GenshBack())?'1':'0';}catch(e){return '0';}})()"
                ) { v ->
                    if (v != null && v.contains("1")) return@evaluateJavascript
                    if (web.canGoBack()) {
                        web.goBack()
                        return@evaluateJavascript
                    }
                    val now = System.currentTimeMillis()
                    if (now - lastBack < 2200) {
                        finish()
                    } else {
                        lastBack = now
                        Toast.makeText(this@MainActivity, "اضغط رجوع مرة أخرى للخروج", Toast.LENGTH_SHORT).show()
                    }
                }
            }
        })

        if (savedInstanceState == null) web.loadUrl(home) else web.restoreState(savedInstanceState)
    }

    private fun setupEdgeToEdge() {
        try {
            window.statusBarColor = Color.TRANSPARENT
            window.navigationBarColor = Color.TRANSPARENT
            if (Build.VERSION.SDK_INT >= 29) {
                window.isNavigationBarContrastEnforced = false
                window.isStatusBarContrastEnforced = false
            }
            if (Build.VERSION.SDK_INT >= 30) {
                window.setDecorFitsSystemWindows(false)
                window.insetsController?.setSystemBarsAppearance(
                    0,
                    WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS or
                        WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS
                )
            } else {
                @Suppress("DEPRECATION")
                window.decorView.systemUiVisibility = View.SYSTEM_UI_FLAG_LAYOUT_STABLE or
                    View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN
            }
        } catch (_: Exception) {
        }
    }

    private fun askNotificationPermission() {
        if (Build.VERSION.SDK_INT >= 33) {
            try {
                if (checkSelfPermission("android.permission.POST_NOTIFICATIONS") != PackageManager.PERMISSION_GRANTED) {
                    requestPermissions(arrayOf("android.permission.POST_NOTIFICATIONS"), 7)
                }
            } catch (_: Exception) {
            }
        }
    }

    private fun isInPip(): Boolean = try {
        Build.VERSION.SDK_INT >= 24 && isInPictureInPictureMode
    } catch (_: Exception) {
        false
    }

    private fun enterPip() {
        if (Build.VERSION.SDK_INT < 26) return
        try {
            val b = PictureInPictureParams.Builder().setAspectRatio(Rational(16, 9)).build()
            enterPictureInPictureMode(b)
        } catch (_: Exception) {
        }
    }

    override fun onUserLeaveHint() {
        super.onUserLeaveHint()
        if (playing && Build.VERSION.SDK_INT >= 26 && !isInPictureInPictureMode) enterPip()
    }

    override fun onPictureInPictureModeChanged(inPip: Boolean, newConfig: Configuration) {
        super.onPictureInPictureModeChanged(inPip, newConfig)
        if (Build.VERSION.SDK_INT >= 26) {
            if (inPip) {
                holder.setPadding(0, 0, 0, 0)
            } else {
                root.requestApplyInsets()
                if (playing) hideSystemBars()
            }
        }
    }

    private fun hideSystemBars() {
        @Suppress("DEPRECATION")
        window.decorView.systemUiVisibility = (View.SYSTEM_UI_FLAG_FULLSCREEN or View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
            or View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY or View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN
            or View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION)
    }

    private fun showSystemBars() {
        @Suppress("DEPRECATION")
        window.decorView.systemUiVisibility = View.SYSTEM_UI_FLAG_VISIBLE
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        web.saveState(outState)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        // Re-check immediately when the launcher hands us a new intent (new install
        // or update): a stale update gate must never outlive the build it belongs to.
        web.post {
            try {
                web.evaluateJavascript("window.__checkAppUpdate&&window.__checkAppUpdate()", null)
            } catch (_: Exception) {
            }
        }
    }

    override fun onResume() {
        super.onResume()
        foreground = true
        try {
            PollReceiver.schedule(this)
        } catch (_: Exception) {
        }
        // A fresh install or an update that just landed re-checks the gate so a
        // stale "1.5 update" overlay never survives on a 1.6 build.
        web.post {
            try {
                web.evaluateJavascript("window.__checkAppUpdate&&window.__checkAppUpdate()", null)
            } catch (_: Exception) {
            }
        }
    }

    override fun onPause() {
        foreground = false
        super.onPause()
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        if (hasFocus && customView != null) hideSystemBars()
    }

    override fun onDestroy() {
        try {
            root.removeView(web)
        } catch (_: Exception) {
        }
        web.destroy()
        super.onDestroy()
    }
}
