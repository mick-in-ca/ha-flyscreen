package io.github.mickinca.flyscreen

import android.annotation.SuppressLint
import android.app.Activity
import android.app.AlarmManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.graphics.Color
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.os.SystemClock
import android.view.Gravity
import android.view.MotionEvent
import android.view.View
import android.view.WindowManager
import android.webkit.JavascriptInterface
import android.webkit.RenderProcessGoneDetail
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.FrameLayout
import android.widget.TextView
import java.io.ByteArrayInputStream
import java.util.Locale
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/**
 * Single activity: shows the pairing screen while unpaired, or the panel page
 * full screen with dim/wake, HA motion wake and shortcut app return once paired.
 */
class MainActivity : Activity() {
    private val mainHandler = Handler(Looper.getMainLooper())
    private val pairingState = PairingState()

    private lateinit var store: PanelStore
    private lateinit var deviceReporter: DeviceReporter
    private var pairingServer: PairingServer? = null
    private var webView: WebView? = null
    private var dimOverlay: View? = null
    private var currentPairing: PanelStore.Pairing? = null
    private var currentSettings: PanelSettings = PanelSettings()
    private var retryScheduled = false
    private var pageFailed = false
    private val wakeGate = WakeGate()
    private var launchedShortcut = false
    private var wakeLock: PowerManager.WakeLock? = null

    private val ticker = object : Runnable {
        override fun run() {
            if (currentPairing == null) {
                refreshPairingUi()
                mainHandler.postDelayed(this, UI_TICK_MS)
            }
        }
    }

    private val retryLoad = Runnable {
        retryScheduled = false
        val pairing = currentPairing ?: return@Runnable
        webView?.loadUrl("${pairing.haUrl.trimEnd('/')}/flyscreen/")
    }

    private val idleDim = Runnable {
        if (currentPairing != null && currentSettings.idleTimeoutSeconds > 0) {
            dimScreen()
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        CrashHandler.install(this)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        enterFullscreen()

        store = PanelStore(this)
        deviceReporter = DeviceReporter(this) {
            mainHandler.post {
                val view = webView ?: return@post
                val pairing = currentPairing ?: return@post
                if (PairingProtocol.isSameOrigin(pairing.haUrl, view.url)) {
                    view.evaluateJavascript("if (window.flyscreenDevice) window.flyscreenDevice();", null)
                }
            }
        }

        val existing = store.loadPairing()
        if (existing != null) {
            showPanel(existing)
        } else {
            showPairing()
        }
    }

    override fun onResume() {
        super.onResume()
        enterFullscreen()
        cancelReturnAlarm()
        val view = webView
        if (currentPairing != null && view != null) {
            deviceReporter.start(view)
            launchedShortcut = false
            wakeScreen()
        } else {
            refreshPairingUi()
            startPairingServer()
            mainHandler.removeCallbacks(ticker)
            mainHandler.postDelayed(ticker, UI_TICK_MS)
        }
    }

    override fun onPause() {
        super.onPause()
        mainHandler.removeCallbacks(ticker)
        mainHandler.removeCallbacks(idleDim)
        deviceReporter.stop()
    }

    override fun onDestroy() {
        super.onDestroy()
        mainHandler.removeCallbacks(ticker)
        mainHandler.removeCallbacks(retryLoad)
        mainHandler.removeCallbacks(idleDim)
        cancelReturnAlarm()
        retryScheduled = false
        deviceReporter.stop()
        wakeLock?.let { if (it.isHeld) it.release() }
        wakeLock = null
        pairingServer?.stop()
        pairingServer = null
        destroyWebView()
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        if (hasFocus) enterFullscreen()
    }

    override fun dispatchTouchEvent(ev: MotionEvent): Boolean {
        if (currentPairing != null) {
            when (wakeGate.onTouchAction(ev.actionMasked)) {
                WakeGate.TouchAction.CONSUME_AND_WAKE -> {
                    showAwakeUi()
                    return true
                }
                WakeGate.TouchAction.CONSUME_SWALLOWED -> return true
                WakeGate.TouchAction.PASS_THROUGH -> {
                    if (ev.actionMasked == MotionEvent.ACTION_DOWN) resetIdleTimer()
                }
            }
        }
        return super.dispatchTouchEvent(ev)
    }

    @Suppress("DEPRECATION")
    private fun enterFullscreen() {
        window.decorView.systemUiVisibility = (
            View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
                or View.SYSTEM_UI_FLAG_FULLSCREEN
                or View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
                or View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN
                or View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION
                or View.SYSTEM_UI_FLAG_LAYOUT_STABLE
            )
    }

    private fun applyScreenBrightness(fraction: Float) {
        val attrs = window.attributes
        attrs.screenBrightness = fraction.coerceIn(DIM_BRIGHTNESS, 1f)
        window.attributes = attrs
    }

    private fun dimScreen() {
        wakeGate.dim()
        dimOverlay?.visibility = View.VISIBLE
        applyScreenBrightness(DIM_BRIGHTNESS)
    }

    private fun showAwakeUi() {
        dimOverlay?.visibility = View.GONE
        applyScreenBrightness(currentSettings.brightnessFraction)
        resetIdleTimer()
    }

    @Suppress("DEPRECATION")
    private fun pulseWakeLock() {
        val lock = wakeLock ?: run {
            val power = getSystemService(Context.POWER_SERVICE) as? PowerManager ?: return
            power.newWakeLock(
                PowerManager.SCREEN_BRIGHT_WAKE_LOCK or PowerManager.ACQUIRE_CAUSES_WAKEUP,
                "flyscreen:wake",
            ).apply {
                setReferenceCounted(false)
                wakeLock = this
            }
        }
        lock.acquire(1000L)
    }

    private fun wakeScreen() {
        wakeGate.wake()
        showAwakeUi()
    }

    private fun remoteWake() {
        pulseWakeLock()
        wakeScreen()
    }

    private fun resetIdleTimer() {
        mainHandler.removeCallbacks(idleDim)
        val timeoutSec = currentSettings.idleTimeoutSeconds
        if (currentPairing != null && timeoutSec > 0) {
            mainHandler.postDelayed(idleDim, timeoutSec * 1000L)
        }
    }

    private fun applySettings(next: PanelSettings) {
        currentSettings = next
        if (wakeGate.isDimmed && next.idleTimeoutSeconds == 0) {
            wakeScreen()
        } else if (!wakeGate.isDimmed) {
            applyScreenBrightness(next.brightnessFraction)
            resetIdleTimer()
        }
    }

    private fun launchShortcutApp(): Boolean {
        val pkg = currentSettings.shortcutPackage
        if (pkg.isBlank()) return false
        val launch = packageManager.getLaunchIntentForPackage(pkg) ?: return false
        launch.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        return try {
            launchedShortcut = true
            startActivity(launch)
            scheduleReturnAlarm()
            true
        } catch (_: Exception) {
            launchedShortcut = false
            false
        }
    }

    private fun returnPendingIntent(): PendingIntent {
        val intent = Intent(this, MainActivity::class.java).apply {
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_SINGLE_TOP)
        }
        return PendingIntent.getActivity(
            this,
            RETURN_REQUEST_CODE,
            intent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
    }

    private fun scheduleReturnAlarm() {
        val seconds = currentSettings.returnAfterSeconds
        if (seconds <= 0) return
        val alarm = getSystemService(Context.ALARM_SERVICE) as? AlarmManager ?: return
        alarm.set(
            AlarmManager.ELAPSED_REALTIME_WAKEUP,
            SystemClock.elapsedRealtime() + seconds * 1000L,
            returnPendingIntent(),
        )
    }

    private fun cancelReturnAlarm() {
        val alarm = getSystemService(Context.ALARM_SERVICE) as? AlarmManager ?: return
        alarm.cancel(returnPendingIntent())
    }

    private fun showPairing() {
        currentPairing = null
        wakeGate.reset()
        launchedShortcut = false
        dimOverlay = null
        mainHandler.removeCallbacks(retryLoad)
        mainHandler.removeCallbacks(idleDim)
        cancelReturnAlarm()
        retryScheduled = false
        deviceReporter.stop()
        destroyWebView()
        applyScreenBrightness(WindowManager.LayoutParams.BRIGHTNESS_OVERRIDE_NONE)

        setContentView(R.layout.activity_pairing)
        findViewById<Button>(R.id.new_code_button).setOnClickListener {
            pairingState.rotate("Showing a new code.")
            refreshPairingUi()
        }

        pairingState.resetForUnpair()
        refreshPairingUi()
        startPairingServer()
        mainHandler.removeCallbacks(ticker)
        mainHandler.postDelayed(ticker, UI_TICK_MS)
    }

    private fun startPairingServer() {
        if (pairingServer != null) return
        val server = PairingServer(
            pairingState = pairingState,
            panelIdentity = { buildIdentity() },
            probeHa = { url -> HaProber.isReachable(url) },
            onPaired = { key, haUrl ->
                store.savePairing(key, haUrl)
                mainHandler.post {
                    pairingServer = null
                    showPanel(PanelStore.Pairing(key, haUrl))
                }
            },
            onStateChanged = {
                mainHandler.post { refreshPairingUi() }
            },
        )
        pairingServer = server
        try {
            server.start()
        } catch (_: Exception) {
            pairingServer = null
            findViewById<TextView?>(R.id.pairing_status)?.text =
                "Could not listen on port ${PairingProtocol.PAIR_PORT}"
        }
    }

    private fun buildIdentity(): PairingServer.PanelIdentity {
        val rawModel = listOf(Build.MANUFACTURER, Build.MODEL)
            .filter { !it.isNullOrBlank() }
            .joinToString(" ")
            .trim()
        val model = PairingProtocol.sanitizePanelText(rawModel, "Android tablet")
        return PairingServer.PanelIdentity(
            id = store.panelId(),
            name = model,
            model = model,
            appVersion = BuildConfig.VERSION_NAME,
        )
    }

    private fun refreshPairingUi() {
        val ipView = findViewById<TextView?>(R.id.ip_address) ?: return
        val codeView = findViewById<TextView?>(R.id.pairing_code) ?: return
        val statusView = findViewById<TextView?>(R.id.pairing_status) ?: return

        ipView.text = NetworkUtils.localIpv4Address() ?: getString(R.string.no_ip)
        val snap = pairingState.snapshot()
        codeView.text = PairingState.formatCode(snap.code)
        val secondsLeft = (snap.expiresInMs / 1000L).toInt()
        val minutes = secondsLeft / 60
        val seconds = secondsLeft % 60
        val expiry = String.format(Locale.US, "Code expires in %d:%02d", minutes, seconds)
        statusView.text = snap.lastNotice?.let { "$it $expiry" } ?: expiry
    }

    @SuppressLint("SetJavaScriptEnabled", "AddJavascriptInterface")
    @Suppress("DEPRECATION")
    private fun showPanel(pairing: PanelStore.Pairing) {
        currentPairing = pairing
        pageFailed = false
        mainHandler.removeCallbacks(ticker)
        pairingServer?.stop()
        pairingServer = null
        destroyWebView()
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O_MR1) {
            setShowWhenLocked(true)
        } else {
            window.addFlags(
                WindowManager.LayoutParams.FLAG_SHOW_WHEN_LOCKED
                    or WindowManager.LayoutParams.FLAG_DISMISS_KEYGUARD,
            )
        }

        val container = FrameLayout(this).apply {
            setBackgroundColor(Color.parseColor("#16181A"))
        }
        val statusOverlay = TextView(this).apply {
            text = getString(R.string.waiting_for_ha)
            setTextColor(Color.parseColor("#F1EFE8"))
            textSize = 24f
            gravity = Gravity.CENTER
            visibility = View.GONE
        }
        val dimView = View(this).apply {
            setBackgroundColor(Color.argb(DIM_OVERLAY_ALPHA, 0, 0, 0))
            isClickable = true
            isFocusable = true
            visibility = View.GONE
        }
        val view = WebView(this).apply {
            setBackgroundColor(Color.parseColor("#16181A"))
            settings.javaScriptEnabled = true
            settings.domStorageEnabled = false
            settings.allowFileAccess = false
            settings.allowContentAccess = false
            settings.cacheMode = WebSettings.LOAD_DEFAULT
            settings.setSupportZoom(false)
            settings.builtInZoomControls = false
            settings.displayZoomControls = false
            addJavascriptInterface(FlyscreenBridge(pairing), "FlyscreenApp")
            webViewClient = object : WebViewClient() {
                override fun shouldOverrideUrlLoading(view: WebView?, request: WebResourceRequest?): Boolean {
                    val url = request?.url?.toString()
                    return !PairingProtocol.isSameOrigin(pairing.haUrl, url)
                }

                @Suppress("OVERRIDE_DEPRECATION")
                override fun shouldOverrideUrlLoading(view: WebView?, url: String?): Boolean =
                    !PairingProtocol.isSameOrigin(pairing.haUrl, url)

                override fun shouldInterceptRequest(
                    view: WebView?,
                    request: WebResourceRequest?,
                ): WebResourceResponse? {
                    val url = request?.url?.toString()
                    if (url != null && !PairingProtocol.isSameOrigin(pairing.haUrl, url)) {
                        return WebResourceResponse(
                            "text/plain",
                            "utf-8",
                            403,
                            "Forbidden",
                            emptyMap(),
                            ByteArrayInputStream(ByteArray(0)),
                        )
                    }
                    return null
                }

                override fun onPageStarted(view: WebView?, url: String?, favicon: android.graphics.Bitmap?) {
                    pageFailed = false
                }

                override fun onPageFinished(view: WebView?, url: String?) {
                    if (!pageFailed) {
                        statusOverlay.visibility = View.GONE
                        view?.visibility = View.VISIBLE
                    }
                }

                override fun onReceivedError(
                    view: WebView?,
                    request: WebResourceRequest?,
                    error: WebResourceError?,
                ) {
                    if (request?.isForMainFrame == true) {
                        handleMainFrameError(view, statusOverlay)
                    }
                }

                override fun onReceivedHttpError(
                    view: WebView?,
                    request: WebResourceRequest?,
                    errorResponse: WebResourceResponse?,
                ) {
                    if (request?.isForMainFrame == true && (errorResponse?.statusCode ?: 0) >= 500) {
                        handleMainFrameError(view, statusOverlay)
                    }
                }

                // Multi-process WebView renderer-gone callback was added in API 26;
                // Android 6-7 run in-process where CrashHandler handles recovery.
                override fun onRenderProcessGone(
                    view: WebView?,
                    detail: RenderProcessGoneDetail?,
                ): Boolean {
                    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                        mainHandler.post {
                            if (currentPairing == pairing) {
                                showPanel(pairing)
                            }
                        }
                        return true
                    }
                    return false
                }
            }
        }

        container.addView(
            view,
            FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT,
            ),
        )
        container.addView(
            statusOverlay,
            FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT,
            ),
        )
        container.addView(
            dimView,
            FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT,
            ),
        )
        setContentView(container)
        webView = view
        dimOverlay = dimView
        deviceReporter.start(view)
        wakeScreen()
        view.loadUrl("${pairing.haUrl.trimEnd('/')}/flyscreen/")
    }

    private fun handleMainFrameError(view: WebView?, statusOverlay: TextView) {
        pageFailed = true
        view?.visibility = View.INVISIBLE
        statusOverlay.visibility = View.VISIBLE
        if (!retryScheduled) {
            retryScheduled = true
            mainHandler.postDelayed(retryLoad, RETRY_LOAD_MS)
        }
    }

    private fun destroyWebView() {
        val view = webView ?: return
        webView = null
        view.removeJavascriptInterface("FlyscreenApp")
        view.stopLoading()
        view.destroy()
    }

    /**
     * Exposed to the page as window.FlyscreenApp. Every method checks that the
     * active WebView URL matches the paired Home Assistant origin.
     */
    private inner class FlyscreenBridge(private val pairing: PanelStore.Pairing) {
        private fun isAllowedOrigin(): Boolean {
            if (currentPairing != pairing) return false
            val view = webView ?: return false
            var currentUrl: String? = null
            if (Looper.myLooper() == Looper.getMainLooper()) {
                currentUrl = view.url
            } else {
                val latch = CountDownLatch(1)
                mainHandler.post {
                    currentUrl = webView?.url
                    latch.countDown()
                }
                if (!latch.await(500, TimeUnit.MILLISECONDS)) return false
            }
            return PairingProtocol.isSameOrigin(pairing.haUrl, currentUrl)
        }

        @JavascriptInterface
        fun key(): String = if (isAllowedOrigin()) pairing.key else ""

        @JavascriptInterface
        fun unpaired() {
            if (!isAllowedOrigin()) return
            mainHandler.post {
                if (currentPairing != pairing) return@post
                store.clearPairing()
                showPairing()
            }
        }

        @JavascriptInterface
        fun device(): String = if (isAllowedOrigin()) deviceReporter.toJson() else "{}"

        @JavascriptInterface
        fun settings(json: String) {
            if (!isAllowedOrigin()) return
            val parsed = PanelSettings.parse(json, currentSettings)
            mainHandler.post {
                if (currentPairing == pairing) applySettings(parsed)
            }
        }

        @JavascriptInterface
        fun wake() {
            if (!isAllowedOrigin()) return
            mainHandler.post {
                if (currentPairing == pairing) remoteWake()
            }
        }

        @JavascriptInterface
        fun shortcutPackage(): String = if (isAllowedOrigin()) currentSettings.shortcutPackage else ""

        @JavascriptInterface
        fun openShortcut(): Boolean {
            if (!isAllowedOrigin()) return false
            var launched = false
            val latch = CountDownLatch(1)
            mainHandler.post {
                if (currentPairing == pairing) {
                    launched = launchShortcutApp()
                }
                latch.countDown()
            }
            return latch.await(500, TimeUnit.MILLISECONDS) && launched
        }
    }

    companion object {
        private const val UI_TICK_MS = 1000L
        private const val RETRY_LOAD_MS = 5000L
        // Keep backlight slightly above 0 and overlay slightly translucent so
        // the dimmed panel stays faintly visible on LCD tablets without waking.
        private const val DIM_BRIGHTNESS = 0.02f
        private const val DIM_OVERLAY_ALPHA = 220
        private const val RETURN_REQUEST_CODE = 2
    }
}
