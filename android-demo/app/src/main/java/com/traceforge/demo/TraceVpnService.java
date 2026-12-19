package com.traceforge.demo;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.net.VpnService;
import android.os.Build;
import android.os.ParcelFileDescriptor;
import androidx.core.app.NotificationCompat;

/**
 * Phase 1 skeleton: establishes the TUN interface and runs a packet
 * pump thread that drains the TUN fd. Full TCP stream reconstruction
 * + forwarding to the embedded pyproxy (127.0.0.1:18081) is the next
 * step — see docs/LIVE-RECORDING-ANDROID.md.
 */
public class TraceVpnService extends VpnService {
    private static final String CHANNEL_ID = "traceforge_vpn";
    private static final int NOTIFICATION_ID = 42;

    private ParcelFileDescriptor tun;
    private Thread pumpThread;
    private volatile boolean running = false;

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        startForegroundWithNotification();
        if (!running) {
            running = true;
            pumpThread = new Thread(this::runPump, "tf-vpn-pump");
            pumpThread.start();
        }
        return START_STICKY;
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
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            startForeground(NOTIFICATION_ID, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_SYSTEM_EXEMPTED);
        } else {
            startForeground(NOTIFICATION_ID, n);
        }
    }

    private void runPump() {
        try {
            tun = new Builder()
                .addAddress("10.8.0.2", 24)
                .addRoute("0.0.0.0", 0)
                .addDnsServer("8.8.8.8")
                .setSession("TraceForge")
                .establish();
            if (tun == null) {
                stopSelf();
                return;
            }
            // Phase 1 stub: drain the TUN fd so the system does not
            // stall. Real IP parsing + TCP forwarding to the local
            // pyproxy endpoint lands in the next step; packets are
            // intentionally dropped for now (logged only).
            byte[] buf = new byte[65535];
            ParcelFileDescriptor.AutoCloseInputStream in =
                new ParcelFileDescriptor.AutoCloseInputStream(tun);
            while (running) {
                int n = in.read(buf);
                if (n < 0) {
                    break;
                }
                // TODO(phase1): parse IP header, demultiplex TCP streams,
                // forward via protect()ed sockets to 127.0.0.1:18081.
            }
            in.close();
        } catch (Exception ignored) {
            // Tunnel errors are non-fatal to the app UI; stop cleanly.
        } finally {
            running = false;
            try {
                if (tun != null) tun.close();
            } catch (Exception ignored) {
            }
        }
    }

    @Override
    public void onRevoke() {
        running = false;
        try {
            if (tun != null) tun.close();
        } catch (Exception ignored) {
        }
        stopSelf();
    }

    @Override
    public void onDestroy() {
        running = false;
        try {
            if (tun != null) tun.close();
        } catch (Exception ignored) {
        }
        super.onDestroy();
    }
}
