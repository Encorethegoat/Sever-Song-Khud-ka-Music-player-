package com.encore.squadbeats

import android.Manifest
import android.annotation.SuppressLint
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.webkit.WebChromeClient
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.FrameLayout
import androidx.appcompat.app.AppCompatActivity
import androidx.core.app.ActivityCompat
import androidx.core.content.ContextCompat
import androidx.core.view.ViewCompat
import androidx.core.view.WindowInsetsCompat
import org.json.JSONObject

class MainActivity : AppCompatActivity() {

    private lateinit var webView: WebView
    private lateinit var audioEngine: NativeAudioEngine
    private var pageLoaded = false
    private var pendingWidgetCmd: String? = null

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        requestNotifPermissionIfNeeded()

        val svcIntent = Intent(this, LocalServerService::class.java)
        ContextCompat.startForegroundService(this, svcIntent)

        audioEngine = NativeAudioEngine(
            context = applicationContext,
            onStateChanged = { playing, pos, dur, statusText ->
                pushJs(
                    "window.onNativeAudioState && window.onNativeAudioState($playing, $pos, $dur, ${JSONObject.quote(statusText)});"
                )
            },
            onTrackEnded = {
                pushJs("window.onNativeAudioEnded && window.onNativeAudioEnded();")
            },
            onError = { msg ->
                pushJs("window.onNativeAudioError && window.onNativeAudioError(${JSONObject.quote(msg)});")
            }
        )

        webView = WebView(this).apply {
            settings.javaScriptEnabled = true
            settings.domStorageEnabled = true
            settings.mediaPlaybackRequiresUserGesture = false
            settings.mixedContentMode = WebSettings.MIXED_CONTENT_ALWAYS_ALLOW
            settings.allowFileAccess = true
            @Suppress("DEPRECATION")
            settings.allowUniversalAccessFromFileURLs = true
            settings.cacheMode = WebSettings.LOAD_DEFAULT
            setBackgroundColor(Color.parseColor("#121212"))
            webChromeClient = WebChromeClient()
            webViewClient = object : WebViewClient() {
                override fun onPageFinished(view: WebView?, url: String?) {
                    super.onPageFinished(view, url)
                    pageLoaded = true
                    pendingWidgetCmd?.let {
                        dispatchWidgetCommand(it)
                        pendingWidgetCmd = null
                    }
                }
            }
            addJavascriptInterface(
                WidgetSyncBridge(
                    context = applicationContext,
                    audioEngine = audioEngine,
                    onStatus = { status ->
                        pushJs("window.onNativeAudioState && window.onNativeAudioState(false, 0, 0, ${JSONObject.quote(status)});")
                    },
                    onAudioError = { errMsg ->
                        pushJs("window.onNativeAudioError && window.onNativeAudioError(${JSONObject.quote(errMsg)});")
                    }
                ),
                "AndroidBridge"
            )
        }

        // Wrap WebView in a container that respects Android 15 status bar & nav bar insets
        val rootContainer = FrameLayout(this).apply {
            setBackgroundColor(Color.parseColor("#111111"))
            addView(
                webView,
                FrameLayout.LayoutParams(
                    FrameLayout.LayoutParams.MATCH_PARENT,
                    FrameLayout.LayoutParams.MATCH_PARENT
                )
            )
        }
        ViewCompat.setOnApplyWindowInsetsListener(rootContainer) { v, insets ->
            val bars = insets.getInsets(WindowInsetsCompat.Type.systemBars())
            v.setPadding(bars.left, bars.top, bars.right, bars.bottom)
            insets
        }
        setContentView(rootContainer)

        handleIncomingIntent(intent)

        // Load UI directly from APK assets for 0ms instant startup
        webView.loadUrl("file:///android_asset/web/index.html")
    }

    private fun pushJs(script: String) {
        runOnUiThread {
            if (::webView.isInitialized && pageLoaded) {
                webView.evaluateJavascript(script, null)
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        handleIncomingIntent(intent)
    }

    private fun handleIncomingIntent(intent: Intent?) {
        val cmd = intent?.getStringExtra(SquadBeatsWidgetProvider.EXTRA_CMD) ?: return
        if (pageLoaded) {
            dispatchWidgetCommand(cmd)
        } else {
            pendingWidgetCmd = cmd
        }
    }

    private fun dispatchWidgetCommand(cmd: String) {
        val safe = cmd.replace("'", "")
        pushJs("window.squadWidgetCommand && window.squadWidgetCommand('$safe');")
    }

    private fun requestNotifPermissionIfNeeded() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            if (ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS)
                != PackageManager.PERMISSION_GRANTED
            ) {
                ActivityCompat.requestPermissions(
                    this,
                    arrayOf(Manifest.permission.POST_NOTIFICATIONS),
                    1001
                )
            }
        }
    }

    override fun onDestroy() {
        audioEngine.destroy()
        super.onDestroy()
    }

    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {
        webView.evaluateJavascript(
            "(function(){ return window.squadHandleBack ? window.squadHandleBack() : false; })()"
        ) { result ->
            if (result != "true") {
                super.onBackPressed()
            }
        }
    }
}
