package com.traceforge.demo;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.net.VpnService;
import android.util.Log;
import android.os.Build;
import android.os.ParcelFileDescriptor;
import androidx.core.app.NotificationCompat;

/**
 * Phase 1: establishes the TUN interface and forwards IPv4/TCP
 * payloads via {@link PacketPump} to real destinations using
 * protect()ed sockets. HTTP(S) interception through the embedded
 * pyproxy (127.0.0.1:18081 CONNECT) hooks in at the flow layer —
 * see docs/LIVE-RECORDING-ANDROID.md.
 */
public class TraceVpnService extends VpnService {
    private static final String CHANNEL_ID = "traceforge_vpn";
    private static final int NOTIFICATION_ID = 42;

    private ParcelFileDescriptor tun;
    private Thread pumpThread;
    private PacketPump pump;
    /**
     * Live instance (same process as the UI). MainActivity calls
     * shutdownNow() on it directly: on the test device, stopService()
     * never delivered onDestroy (proven by breadcrumbs: onStart +
     * establish present, onDestroy/shutdownPump absent), so relying
     * on the framework to destroy us left the tunnel up forever.
     */
    public static volatile TraceVpnService instance;

    private volatile boolean running = false;
    /**
     * True from establish() until the pump thread has really exited.
     * MainActivity reads this so the button reflects the service's
     * actual state instead of a local bool: on device, after stop
     * the UI showed "Start VPN" while the system key icon (live
     * tunnel) was still present.
     */
    public static volatile boolean pumpRunning = false;
    /** Human-readable outcome of the last shutdownPump join; for the stop watchdog UI. */
    public static volatile String lastStopInfo = "";

    @Override
    public void onCreate() {
        super.onCreate();
        instance = this;
        dbg("onCreate");
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        dbg("onStartCommand intent=" + (intent == null ? "null" : "set"));
        startForegroundWithNotification();
        if (intent == null) {
            // System restarted us after a kill with no command intent.
            // Do not resurrect the tunnel on our own: the user may have
            // stopped capture, and re-establishing silently would leave
            // the UI showing VPN off while traffic is black-holed.
            stopSelf(startId);
            return START_NOT_STICKY;
        }
        if (!running) {
            running = true;
            final String hostsExtra = intent.getStringExtra("allowed_hosts");
            pumpThread = new Thread(() -> runPump(hostsExtra), "tf-vpn-pump");
            pumpThread.start();
        }
        return START_NOT_STICKY;
    }

    private void startForegroundWithNotification() {
        NotificationManager nm = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O && nm != null) {
            NotificationChannel ch = new NotificationChannel(
                CHANNEL_ID, "TraceForge VPN", NotificationManager.IMPORTANCE_LOW);
            nm.createNotificationChannel(ch);
        }
        Intent tap = new Intent(this, MainActivity.class);
        PendingIntent pi = PendingIntent.getActivity(this, 0, tap,
            PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        Notification n = new NotificationCompat.Builder(this, CHANNEL_ID)
            .setSmallIcon(android.R.drawable.stat_sys_upload_done)
            .setContentTitle("TraceForge VPN active")
            .setContentText("Capturing traffic to local proxy 127.0.0.1:18081")
            .setContentIntent(pi)
            .setOngoing(true)
            .build();
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
                startForeground(NOTIFICATION_ID, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_SYSTEM_EXEMPTED);
            } else {
                startForeground(NOTIFICATION_ID, n);
            }
        } catch (Exception e) {
            // Never let a notification-type mismatch kill the service.
            Log.w("TraceVpnService", "startForeground failed, retrying plain", e);
            try {
                startForeground(NOTIFICATION_ID, n);
            } catch (Exception e2) {
                Log.e("TraceVpnService", "startForeground retry failed", e2);
            }
        }
    }

    private void runPump(String allowedHostsCsv) {
        try {
            tun = new Builder()
                .addAddress("10.8.0.2", 24)
                .addRoute("0.0.0.0", 0)
                .addDnsServer("8.8.8.8")
                .setBlocking(true)
                .setMtu(1500)
                .addDisallowedApplication(getPackageName())
                .setSession("TraceForge")
                .establish();
            if (tun == null) {
                stopSelf();
                return;
            }
            pumpRunning = true;
            dbg("establish ok");
            java.util.Set<String> hosts = new java.util.HashSet<>();
            if (allowedHostsCsv != null) {
                for (String h : allowedHostsCsv.split(",")) {
                    String t = h.trim();
                    if (!t.isEmpty()) hosts.add(t);
                }
            }
            pump = new PacketPump(this, true, hosts);
            pump.run(tun.getFileDescriptor(),
                new ParcelFileDescriptor.AutoCloseOutputStream(tun));
        } catch (Exception e) {
            Log.e("TraceVpnService", "pump crashed", e);
        } finally {
            running = false;
            if (pump != null) pump.stop();
            try {
                if (tun != null) tun.close();
            } catch (Exception ignored) {
            }
            pumpRunning = false;
        }
    }

    /**
     * Direct shutdown entry point for the UI (same process),
     * bypassing stopService()/onDestroy delivery entirely:
     * stop the pump, close the TUN, stopSelf —
     * all on a background thread so the UI never blocks on join.
     */
    public void shutdownNow() {
        dbg("shutdownNow from UI");
        new Thread(() -> {
            shutdownPump();
            stopSelf();
        }, "tf-stop").start();
    }

    @Override
    public void onRevoke() {
        dbg("onRevoke");
        shutdownPump();
        stopSelf();
    }

    @Override
    public void onDestroy() {
        dbg("onDestroy");
        if (instance == this) instance = null;
        shutdownPump();
        super.onDestroy();
    }

    /**
     * Persist a timestamped breadcrumb so the next app launch can
     * show exactly how far stop got (logcat of this app is not
     * readable from outside on the test device). MainActivity
     * displays and clears these in onResume.
     */
    private void dbg(String event) {
        try {
            android.content.SharedPreferences p =
                getSharedPreferences("tfdebug", MODE_PRIVATE);
            String prev = p.getString("events", "");
            String line = System.currentTimeMillis() + " " + event + "\n";
            p.edit().putString("events", line + prev).apply();
        } catch (Exception ignored) {}
    }

    /**
     * Stop the pump first: stop() closes the TUN input stream, which
     * unblocks the pump thread parked in read(). Only then close the
     * interface. Closing just the ParcelFileDescriptor from this
     * thread left the blocked read (and the tunnel) alive, so traffic
     * kept black-holing after the user pressed stop.
     */
    private void shutdownPump() {
        Log.i("TraceVpnService", "shutdownPump: stopping pump, closing TUN");
        dbg("shutdownPump start");
        running = false;
        if (pump != null) pump.stop();
        ParcelFileDescriptor fd = tun;
        tun = null;
        try {
            if (fd != null) fd.close();
        } catch (Exception ignored) {
        }
        // Interrupt + bounded join (ToyVpn/PCAPdroid both wait for
        // their loop threads): if the reader is still alive after
        // this, the tunnel is not really down yet no matter what
        // the UI shows — pumpRunning stays true in that case.
        Thread t = pumpThread;
        if (t != null && t != Thread.currentThread()) {
            t.interrupt();
            try {
                t.join(2000);
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
            }
            Log.i("TraceVpnService",
                "pump thread alive after stop join: " + t.isAlive());
            lastStopInfo = "pumpAliveAfterJoin=" + t.isAlive();
            dbg("join done alive=" + t.isAlive()
                + " readLoopExited=" + PacketPump.readLoopExited
                + " nonblocking=" + PacketPump.nonblockingOk
                + " flows=" + (pump != null ? pump.activeFlows() : -1)
                + " fwd=" + (pump != null ? pump.forwardedBytes() : -1)
                + " dropped=" + (pump != null ? pump.droppedPackets() : -1));
        } else {
            lastStopInfo = "noPumpThreadToJoin";
            dbg("no thread to join");
        }
    }
}
