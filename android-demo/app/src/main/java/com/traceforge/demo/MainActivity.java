package com.traceforge.demo;

import android.content.Intent;
import android.content.SharedPreferences;
import android.net.VpnService;
import android.net.Uri;
import android.os.Bundle;
import android.os.Environment;
import android.text.InputType;
import android.text.SpannableString;
import android.text.Spanned;
import android.text.method.LinkMovementMethod;
import android.text.style.ClickableSpan;
import android.view.View;
import android.widget.Button;
import android.widget.EditText;
import android.widget.TextView;
import android.widget.Toast;
import androidx.activity.result.ActivityResultLauncher;
import androidx.activity.result.contract.ActivityResultContracts;
import androidx.appcompat.app.AlertDialog;
import androidx.appcompat.app.AppCompatActivity;
import androidx.core.content.FileProvider;
import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;
import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

public class MainActivity extends AppCompatActivity {
    private TextView output;
    private EditText hostInput;
    private TextView statusTitle;
    private TextView statusSub;
    private View statusDot;
    private TextView recentName;
    private TextView recentMeta;
    private Button recentBtn;
    private Button statsBtn;
    private Button searchBtn;
    private Button replayBtn;
    private Button exportBtn;
    private Button shareBtn;
    private Button exportWalBtn;
    private Button vpnBtn;
    private boolean vpnOn = false;
    /** Last diagnostics handed to the UI (survives consume-then-overwrite). */
    private String lastDiag = "";
    /** Full untruncated output text (for Copy); screen shows a capped slice. */
    private String lastOutputFull = "";
    private static final Pattern ENTRY_HEADER =
        Pattern.compile("(?m)^(>>|  )#(\\d+)\\s");
    private static final int MAX_DISPLAY_CHARS = 8000;
    private String currentPath;
    private String currentName;
    private String lastReportPath;
    private SharedPreferences prefs;
    private final ActivityResultLauncher<Intent> picker =
        registerForActivityResult(new ActivityResultContracts.StartActivityForResult(), result -> {
            if (result.getResultCode() != RESULT_OK || result.getData() == null
                    || result.getData().getData() == null) {
                return;
            }
            Uri uri = result.getData().getData();
            inspectUri(uri);
        });

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_main);
        if (!Python.isStarted()) {
            Python.start(new AndroidPlatform(this));
        }
        prefs = getSharedPreferences("traceforge_recent", MODE_PRIVATE);
        output = findViewById(R.id.output);
        statusTitle = findViewById(R.id.statusTitle);
        statusSub = findViewById(R.id.statusSub);
        statusDot = findViewById(R.id.statusDot);
        recentName = findViewById(R.id.recentName);
        recentMeta = findViewById(R.id.recentMeta);
        output.setMovementMethod(LinkMovementMethod.getInstance());
        hostInput = findViewById(R.id.hostInput);
        android.widget.ImageButton copyBtn = findViewById(R.id.copyOutputBtn);
        copyBtn.setOnClickListener(v -> copyOutput());
        output.setOnLongClickListener(v -> {
            copyOutput();
            return true;
        });
        Button demoBtn = findViewById(R.id.inspectBtn);
        demoBtn.setOnClickListener(v -> runPy(() ->
            Python.getInstance().getModule("cassetteagent")
                .callAttr("inspect_demo").toString()));
        Button pickBtn = findViewById(R.id.pickBtn);
        pickBtn.setOnClickListener(v -> {
            Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT);
            intent.addCategory(Intent.CATEGORY_OPENABLE);
            intent.setType("*/*");
            picker.launch(intent);
        });
        exportBtn = findViewById(R.id.exportBtn);
        exportBtn.setOnClickListener(v -> exportReport());
        recentBtn = findViewById(R.id.recentBtn);
        recentBtn.setOnClickListener(v -> {
            java.util.List<String> hist = recentHistory();
            if (hist.isEmpty()) {
                Toast.makeText(this, "No recent WAL yet — pick a file first",
                    Toast.LENGTH_SHORT).show();
                return;
            }
            String[] names = new String[hist.size()];
            for (int i = 0; i < hist.size(); i++) {
                names[i] = new File(hist.get(i)).getName();
            }
            new AlertDialog.Builder(this)
                .setTitle("Recent WAL files (newest first)")
                .setItems(names, (dialog, which) -> {
                    currentPath = hist.get(which);
                    currentName = names[which];
                    runPy(() -> Python.getInstance().getModule("cassetteagent")
                        .callAttr("inspect_wal", currentPath, -1).toString());
                })
                .show();
        });
        Button downloadsBtn = findViewById(R.id.downloadsBtn);
        downloadsBtn.setOnClickListener(v -> listDownloads());
        searchBtn = findViewById(R.id.searchBtn);
        searchBtn.setOnClickListener(v -> searchWal());
        shareBtn = findViewById(R.id.shareBtn);
        shareBtn.setOnClickListener(v -> shareReport());
        vpnBtn = findViewById(R.id.vpnBtn);
        vpnBtn.setOnClickListener(v -> toggleVpn());
        refreshVpnButton();
        Button liveStartBtn = findViewById(R.id.liveStartBtn);
        liveStartBtn.setOnClickListener(v -> startLiveProxy());
        Button liveStopBtn = findViewById(R.id.liveStopBtn);
        liveStopBtn.setOnClickListener(v -> stopLiveProxyUi());
        Button liveStatusBtn = findViewById(R.id.liveStatusBtn);
        liveStatusBtn.setOnClickListener(v -> runPy(() -> {
            String conf = new File(getFilesDir(), "pyproxy-ca").getAbsolutePath();
            Python.getInstance().getModule("cassetteagent")
                .callAttr("live_proxy_ca", conf);
            return Python.getInstance().getModule("cassetteagent")
                .callAttr("live_proxy_status").toString()
                + "\nCA cert: " + conf + "/ca.pem"
                + "\n(Phase 1: point a browser/app proxy at 127.0.0.1:18081;"
                + " VPN packet pump is the next step.)";
        }));
        statsBtn = findViewById(R.id.statsBtn);
        statsBtn.setOnClickListener(v -> {
            if (currentPath == null) {
                Toast.makeText(this, "Pick a WAL file first", Toast.LENGTH_SHORT).show();
                return;
            }
            runPy(() -> Python.getInstance().getModule("cassetteagent")
                .callAttr("wal_stats", currentPath).toString());
        });
        replayBtn = findViewById(R.id.replayBtn);
        replayBtn.setOnClickListener(v -> replayCheck());
        exportWalBtn = findViewById(R.id.exportWalBtn);
        exportWalBtn.setOnClickListener(v -> exportWal());
        refreshStatusCard(false);
        refreshRecentPreview();
        refreshToolButtons();
    }

    private void refreshStatusCard(boolean running) {
        if (statusTitle == null) return;
        if (running) {
            statusTitle.setText("Live proxy running");
            statusSub.setText("127.0.0.1:18081 · Recording to live.wal");
            statusDot.setBackgroundResource(R.drawable.tf_dot_running);
        } else {
            statusTitle.setText("Live proxy stopped");
            statusSub.setText("127.0.0.1:18081 · Not recording");
            statusDot.setBackgroundResource(R.drawable.tf_dot_stopped);
        }
    }

    private void refreshRecentPreview() {
        java.util.List<String> hist = recentHistory();
        if (hist.isEmpty()) {
            if (recentName != null) recentName.setText("No recent file yet");
            if (recentMeta != null) recentMeta.setText("Pick a .wal file to see it here");
            return;
        }
        File f = new File(hist.get(0));
        if (recentName != null) recentName.setText(f.getName());
        if (recentMeta != null) {
            long size = f.length();
            String sizeText = size < 1024 ? size + " B" : (size / 1024) + " KB";
            recentMeta.setText("Tap Open to inspect · " + sizeText);
        }
    }

    private void refreshToolButtons() {
        boolean has = currentPath != null && new File(currentPath).exists();
        if (statsBtn != null) statsBtn.setEnabled(has);
        if (searchBtn != null) searchBtn.setEnabled(has);
        if (replayBtn != null) replayBtn.setEnabled(has);
        if (exportBtn != null) exportBtn.setEnabled(has);
        if (shareBtn != null) shareBtn.setEnabled(has && lastReportPath != null);
        if (exportWalBtn != null) exportWalBtn.setEnabled(has);
    }

    private void inspectUri(Uri uri) {
        new Thread(() -> {
            String result;
            try {
                File tmp = File.createTempFile("picked_", ".wal", getCacheDir());
                try (InputStream in = getContentResolver().openInputStream(uri);
                     FileOutputStream out = new FileOutputStream(tmp)) {
                    byte[] buf = new byte[8192];
                    int n;
                    while ((n = in.read(buf)) > 0) {
                        out.write(buf, 0, n);
                    }
                }
                currentPath = tmp.getAbsolutePath();
                currentName = tmp.getName();
                rememberRecent(currentPath);
                result = Python.getInstance().getModule("cassetteagent")
                    .callAttr("inspect_wal", currentPath, -1).toString();
            } catch (Exception e) {
                result = "ERROR: " + e.getMessage();
            }
            String r = result;
            runOnUiThread(() -> {
                showResult(r);
                refreshRecentPreview();
                refreshToolButtons();
            });
        }).start();
    }

    private void listDownloads() {
        new Thread(() -> {
            String result;
            try {
                File dir = Environment.getExternalStoragePublicDirectory(
                    Environment.DIRECTORY_DOWNLOADS);
                com.chaquo.python.PyObject names = Python.getInstance().getModule("cassetteagent")
                    .callAttr("list_download_wals", dir.getAbsolutePath());
                StringBuilder sb = new StringBuilder("WAL files in Download:\n");
                java.util.List<String> walNames = new java.util.ArrayList<>();
                if (names != null) {
                    for (Object n : names.asList()) {
                        walNames.add(String.valueOf(n));
                    }
                }
                if (walNames.isEmpty()) {
                    sb.append("(none found)");
                } else {
                    for (int i = 0; i < walNames.size(); i++) {
                        sb.append(">").append(i + 1).append("< ")
                          .append(walNames.get(i)).append("\n");
                    }
                    sb.append("\nTap a number to open that file.");
                }
                result = sb.toString();
                final java.util.List<String> walNamesFinal = walNames;
                final File dlDir = dir;
                final String r2 = result;
                runOnUiThread(() -> {
                    if (walNamesFinal.isEmpty()) {
                        showResult(r2);
                        return;
                    }
                    SpannableString sp = new SpannableString(r2);
                    Matcher m = Pattern.compile("(?m)^>(\\d+)< ").matcher(r2);
                    while (m.find()) {
                        int idx = Integer.parseInt(m.group(1)) - 1;
                        sp.setSpan(new ClickableSpan() {
                            @Override public void onClick(View widget) {
                                openDownloadWal(dlDir, walNamesFinal.get(idx));
                            }
                        }, m.start(), m.end(), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
                    }
                    output.setText(sp, TextView.BufferType.SPANNABLE);
                });
                return;
            } catch (Exception e) {
                result = "ERROR: " + e.getMessage();
            }
            String r = result;
            runOnUiThread(() -> showResult(r));
        }).start();
    }

    private void searchWal() {
        if (currentPath == null) {
            Toast.makeText(this, "Pick a WAL file first", Toast.LENGTH_SHORT).show();
            return;
        }
        EditText input = new EditText(this);
        input.setInputType(InputType.TYPE_CLASS_TEXT);
        input.setHint("URL substring, e.g. example.com");
        new AlertDialog.Builder(this)
            .setTitle("Search this WAL")
            .setView(input)
            .setPositiveButton("Search", (dialog, which) -> {
                String q = input.getText().toString();
                runPy(() -> Python.getInstance().getModule("cassetteagent")
                    .callAttr("inspect_wal_search", currentPath, q).toString());
            })
            .setNegativeButton("Cancel", null)
            .show();
    }

    private void exportReport() {
        if (currentPath == null) {
            Toast.makeText(this, "Pick a WAL file first", Toast.LENGTH_SHORT).show();
            return;
        }
        new Thread(() -> {
            String result;
            try {
                String base = currentName == null ? "trace" : currentName;
                if (base.endsWith(".wal")) {
                    base = base.substring(0, base.length() - 4);
                }
                File dir = Environment.getExternalStoragePublicDirectory(
                    Environment.DIRECTORY_DOWNLOADS);
                File out = new File(dir, base + "-report.md");
                Python.getInstance().getModule("cassetteagent")
                    .callAttr("export_report", currentPath, out.getAbsolutePath());
                lastReportPath = out.getAbsolutePath();
                result = "Report saved:\nDownload/" + out.getName();
            } catch (Exception e) {
                result = "ERROR: " + e.getMessage();
            }
            String r = result;
            runOnUiThread(() -> {
                showResult(r);
                Toast.makeText(this, r, Toast.LENGTH_LONG).show();
            });
        }).start();
    }

    private void shareReport() {
        if (lastReportPath == null) {
            Toast.makeText(this, "Export a report first", Toast.LENGTH_SHORT).show();
            return;
        }
        try {
            File f = new File(lastReportPath);
            Uri uri = FileProvider.getUriForFile(this, "com.traceforge.demo.fileprovider", f);
            Intent intent = new Intent(Intent.ACTION_SEND);
            intent.setType("text/plain");
            intent.putExtra(Intent.EXTRA_STREAM, uri);
            intent.putExtra(Intent.EXTRA_SUBJECT, "CassetteAgent trace report");
            intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
            startActivity(Intent.createChooser(intent, "Share report"));
        } catch (Exception e) {
            Toast.makeText(this, "ERROR: " + e.getMessage(), Toast.LENGTH_LONG).show();
        }
    }

    private void replayCheck() {
        if (currentPath == null) {
            Toast.makeText(this, "Pick a WAL file first", Toast.LENGTH_SHORT).show();
            return;
        }
        EditText methodInput = new EditText(this);
        methodInput.setText("GET");
        EditText urlInput = new EditText(this);
        urlInput.setHint("https://api.example.com/v1/chat");
        android.widget.LinearLayout box = new android.widget.LinearLayout(this);
        box.setOrientation(android.widget.LinearLayout.VERTICAL);
        box.addView(methodInput);
        box.addView(urlInput);
        new AlertDialog.Builder(this)
            .setTitle("Replay-check (offline)")
            .setView(box)
            .setPositiveButton("Replay", (dialog, which) -> {
                String method = methodInput.getText().toString().trim();
                String url = urlInput.getText().toString().trim();
                if (method.isEmpty() || url.isEmpty()) {
                    Toast.makeText(this, "Enter method and URL", Toast.LENGTH_SHORT).show();
                    return;
                }
                runPy(() -> Python.getInstance().getModule("cassetteagent")
                    .callAttr("replay_check", currentPath, method, url, "").toString());
            })
            .setNegativeButton("Cancel", null)
            .show();
    }

    private void exportWal() {
        if (currentPath == null) {
            Toast.makeText(this, "Pick a WAL file first", Toast.LENGTH_SHORT).show();
            return;
        }
        new Thread(() -> {
            String result;
            try {
                String base = currentName == null ? "trace" : currentName;
                if (base.endsWith(".wal")) {
                    base = base.substring(0, base.length() - 4);
                }
                File dir = Environment.getExternalStoragePublicDirectory(
                    Environment.DIRECTORY_DOWNLOADS);
                File out = new File(dir, base + "-regression.wal");
                result = Python.getInstance().getModule("cassetteagent")
                    .callAttr("export_regression_wal", currentPath, out.getAbsolutePath())
                    .toString();
            } catch (Exception e) {
                result = "ERROR: " + e.getMessage();
            }
            String r = result;
            runOnUiThread(() -> {
                showResult(r);
                Toast.makeText(this, r, Toast.LENGTH_LONG).show();
            });
        }).start();
    }

    private java.util.List<String> recentHistory() {
        java.util.List<String> out = new java.util.ArrayList<>();
        String blob = prefs.getString("recent_wals", prefs.getString("last_wal", ""));
        if (blob != null && !blob.isEmpty()) {
            for (String p : blob.split("\n")) {
                if (!p.isEmpty() && new File(p).exists()) {
                    out.add(p);
                }
            }
        }
        return out;
    }

    private void rememberRecent(String path) {
        java.util.List<String> hist = recentHistory();
        hist.remove(path);
        hist.add(0, path);
        while (hist.size() > 10) {
            hist.remove(hist.size() - 1);
        }
        prefs.edit()
            .putString("last_wal", path)
            .putString("recent_wals", String.join("\n", hist))
            .apply();
    }

    private void openDownloadWal(File dir, String name) {
        File src = new File(dir, name);
        if (!src.exists()) {
            Toast.makeText(this, "File no longer exists: " + name,
                Toast.LENGTH_SHORT).show();
            return;
        }
        new Thread(() -> {
            String result;
            try {
                File tmp = File.createTempFile("picked_", ".wal", getCacheDir());
                try (java.io.FileInputStream in = new java.io.FileInputStream(src);
                     FileOutputStream out = new FileOutputStream(tmp)) {
                    byte[] buf = new byte[8192];
                    int n;
                    while ((n = in.read(buf)) > 0) {
                        out.write(buf, 0, n);
                    }
                }
                currentPath = tmp.getAbsolutePath();
                currentName = tmp.getName();
                rememberRecent(currentPath);
                result = Python.getInstance().getModule("cassetteagent")
                    .callAttr("inspect_wal", currentPath, -1).toString();
            } catch (Exception e) {
                result = "ERROR: " + e.getMessage();
            }
            String r = result;
            runOnUiThread(() -> {
                showResult(r);
                refreshRecentPreview();
                refreshToolButtons();
            });
        }).start();
    }

    /** Host(s) to record, comma-separated; typed in the LIVE CAPTURE box. */
    private String allowedHostsCsv() {
        String h = hostInput == null ? ""
            : hostInput.getText().toString().trim();
        return h.isEmpty() ? "example.com" : h;
    }

    private void startLiveProxy() {
        // Immediate feedback: the Python proxy start is async and
        // its result used to be the first sign of life (seconds
        // later, or only after leaving/re-entering the app).
        showResult("Starting live proxy...");
        new Thread(() -> {
            String result;
            try {
                // The proxy always writes to its own live.wal. Never reuse
                // a picked/inspected file: that would corrupt the user's
                // original and fail on read-only cache copies.
                File wal = new File(getFilesDir(), "live.wal");
                File conf = new File(getFilesDir(), "pyproxy-ca");
                if (!wal.exists()) {
                    boolean created = wal.createNewFile();
                    if (!created && !wal.exists()) {
                        throw new java.io.IOException("Could not create live.wal");
                    }
                }
                currentPath = wal.getAbsolutePath();
                currentName = wal.getName();
                rememberRecent(currentPath);
                result = Python.getInstance().getModule("cassetteagent")
                    .callAttr("start_live_proxy", currentPath,
                        conf.getAbsolutePath(), allowedHostsCsv(), 18081)
                    .toString();
            } catch (Exception e) {
                result = "ERROR: " + e.getMessage();
            }
            String r = result;
            runOnUiThread(() -> {
                showResult(r);
                refreshStatusCard(!r.startsWith("ERROR"));
                refreshRecentPreview();
                refreshToolButtons();
            });
        }).start();
    }

    private void stopLiveProxyUi() {
        runPy(() -> {
            String s = Python.getInstance().getModule("cassetteagent")
                .callAttr("stop_live_proxy").toString();
            return s;
        });
        refreshStatusCard(false);
    }

    private void refreshVpnButton() {
        if (vpnBtn == null) return;
        // Reflect the service's real state, not just our local bool:
        // after stop, the pump may still be exiting (system key icon
        // still shown) — the button must keep saying Stop until then.
        boolean actuallyOn = vpnOn || TraceVpnService.pumpRunning;
        vpnBtn.setText(actuallyOn ? "Stop VPN capture"
            : "Start VPN — experimental, may break internet");
    }

    private void toggleVpn() {
        if (vpnOn || TraceVpnService.pumpRunning) {
            stopVpnService();
            return;
        }
        // Experimental VPN can break connectivity (seen on device:
        // 'no Internet / Private DNS cannot be accessed'). Confirm
        // first so a stray tap never kills the user's internet.
        new AlertDialog.Builder(this)
            .setTitle("Start experimental VPN?")
            .setMessage("Live capture is still Phase 1. While VPN is ON, "
                + "internet may stop. All file-inspect features work "
                + "without VPN. Continue only to test capture.")
            .setPositiveButton("Start VPN", (dialog, which) -> startVpnAfterConsent())
            .setNegativeButton("Cancel", null)
            .show();
    }

    private void startVpnAfterConsent() {
        // Android 13+ needs POST_NOTIFICATIONS before a foreground
        // service notification is shown; ask first, then proxy + VPN.
        if (android.os.Build.VERSION.SDK_INT >= 33
            && checkSelfPermission(android.Manifest.permission.POST_NOTIFICATIONS)
                != android.content.pm.PackageManager.PERMISSION_GRANTED) {
            requestPermissions(
                new String[]{android.Manifest.permission.POST_NOTIFICATIONS}, 0x5651);
        }
        // Start the live proxy FIRST so recordings land in live.wal from
        // the moment the VPN comes up, then ask system VPN permission.
        startLiveProxy();
        Intent prepare = VpnService.prepare(this);
        if (prepare != null) {
            // System consent dialog; do NOT start the foreground service
            // yet — starting it while the dialog is showing crashes the
            // app to the launcher on some OEM builds. Service starts in
            // onActivityResult after the user taps Allow.
            startActivityForResult(prepare, 0x5650);
            Toast.makeText(this, "Allow VPN connection to start TraceForge capture",
                Toast.LENGTH_LONG).show();
            return;
        }
        startVpnService();
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode == 0x5650 && resultCode == RESULT_OK) {
            startVpnService();
        } else if (requestCode == 0x5650) {
            showResult("VPN permission denied — proxy stays up, "
                + "but no traffic is captured until VPN is allowed.");
        }
    }

    /**
     * Read+clear persisted stop/flow diagnostics (survives the
     * watchdog process kill via SharedPreferences) and cache them
     * so a later watchdog message cannot overwrite them unseen.
     */
    private String consumeDiagnostics() {
        try {
            android.content.SharedPreferences p =
                getSharedPreferences("tfdebug", MODE_PRIVATE);
            String events = p.getString("events", "");
            String fevents = p.getString("flowevents", "");
            if (!events.isEmpty() || !fevents.isEmpty()) {
                p.edit().remove("events").remove("flowevents").apply();
                String fresh = "Diagnostics:\n" + events + "\nFlows:\n" + fevents;
                // Accumulate across consumes: an earlier onResume may
                // have consumed mid-session flow lines; never lose them
                // to a later overwrite (seen on device in v0.41 test).
                lastDiag = lastDiag.isEmpty() ? fresh : fresh + "\n---\n" + lastDiag;
                if (lastDiag.length() > 12000) {
                    lastDiag = lastDiag.substring(0, 12000);
                }
            }
        } catch (Exception ignored) {}
        return lastDiag;
    }

    @Override
    protected void onResume() {
        super.onResume();
        // Coming back to the app: sync the button with whether the
        // pump thread has actually exited since we last looked.
        refreshVpnButton();
        // Only surface diagnostics after the pump has stopped:
        // mid-session resumes used to clobber the live output with
        // a huge text set (visible jank) — the watchdog appends
        // them to the stop message instead.
        if (!TraceVpnService.pumpRunning) {
            String d = consumeDiagnostics();
            if (!d.isEmpty()) {
                showResult("Last stop diagnostics:\n" + d);
            }
        }
    }

    private void stopVpnService() {
        stopService(new Intent(this, TraceVpnService.class));
        // stopService() alone never delivered onDestroy on the test
        // device (breadcrumbs proved it), so also shut the service
        // down directly in-process (same process, no IPC needed).
        TraceVpnService svc = TraceVpnService.instance;
        if (svc != null) svc.shutdownNow();
        vpnOn = false;
        refreshVpnButton();
        runPy(() -> Python.getInstance().getModule("cassetteagent")
            .callAttr("stop_live_proxy").toString());
        refreshStatusCard(false);
        showResult(TraceVpnService.pumpRunning
            ? "VPN stop requested — pump still exiting. The key icon "
              + "stays until it finishes; check back in a few seconds."
            : "VPN stopped. Traffic is direct again.");
        // Watchdog: in v0.33/v0.34 device tests the key icon (live
        // tunnel) was still present >60s after stop, i.e. close +
        // poll + join did not kill the reader on this device.
        // If the pump is still alive 5s after stop, warn with the
        // diagnostics we have, then kill this process: the kernel
        // releases every fd on process death, so the TUN dies and
        // internet returns without a phone restart. Normal stops
        // exit in well under a second and never reach the kill.
        new android.os.Handler(android.os.Looper.getMainLooper())
            .postDelayed(() -> {
                refreshVpnButton();
                if (vpnOn) return; // user already started again
                if (!TraceVpnService.pumpRunning) {
                    String d = consumeDiagnostics();
                    showResult("VPN stopped. Traffic is direct again."
                        + (d.isEmpty() ? "" : "\n\n" + d));
                    return;
                }
                String d = consumeDiagnostics();
                showResult("Pump still alive 5s after stop "
                    + "(nonblocking=" + PacketPump.nonblockingOk
                    + ", readLoopExited=" + PacketPump.readLoopExited
                    + ", " + TraceVpnService.lastStopInfo + "). Restarting "
                    + "the app process so the tunnel dies — reopen "
                    + "the app afterwards."
                    + (d.isEmpty() ? "" : "\n\n" + d));
                new android.os.Handler(android.os.Looper.getMainLooper())
                    .postDelayed(
                        () -> android.os.Process.killProcess(
                            android.os.Process.myPid()),
                        8000);
            }, 5000);
    }

    private void startVpnService() {
        Intent i = new Intent(this, TraceVpnService.class);
        // Same allowlist the recorder uses, so pump and recorder agree.
        i.putExtra("allowed_hosts", allowedHostsCsv());
        if (android.os.Build.VERSION.SDK_INT >= android.os.Build.VERSION_CODES.O) {
            startForegroundService(i);
        } else {
            startService(i);
        }
        vpnOn = true;
        refreshVpnButton();
        showResult("VPN started. HTTPS to " + allowedHostsCsv() + " is recorded via "
            + "127.0.0.1:18081; DNS and other traffic go direct. "
            + "Open a site in the browser, then inspect live.wal.");
    }

    private void copyOutput() {
        android.content.ClipData clip = android.content.ClipData.newPlainText(
            "TraceForge output", lastOutputFull);
        android.content.ClipboardManager cm =
            (android.content.ClipboardManager)
                getSystemService(android.content.Context.CLIPBOARD_SERVICE);
        if (cm != null) {
            cm.setPrimaryClip(clip);
            Toast.makeText(this,
                "Output copied (" + lastOutputFull.length() + " chars)",
                Toast.LENGTH_SHORT).show();
        }
    }

    private void showResult(String text) {
        lastOutputFull = text;
        // Cap what the TextView lays out: dumping a multi-MB inspect
        // result into the view froze the screen on device. Full text
        // stays available via Copy output.
        String shown = text;
        if (text.length() > MAX_DISPLAY_CHARS) {
            shown = text.substring(0, MAX_DISPLAY_CHARS)
                + "\n... (output truncated on screen — tap Copy output for full text)";
        }
        // Make "#N" entry headers clickable to load details.
        SpannableString sp = new SpannableString(shown);
        Matcher m = ENTRY_HEADER.matcher(shown);
        while (m.find()) {
            int start = m.start();
            int end = m.end();
            int num = Integer.parseInt(m.group(2));
            sp.setSpan(new ClickableSpan() {
                @Override public void onClick(View widget) {
                    if (currentPath != null) {
                        runPy(() -> Python.getInstance().getModule("cassetteagent")
                            .callAttr("inspect_wal", currentPath, num).toString());
                    }
                }
            }, start, end, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
        }
        output.setText(sp, TextView.BufferType.SPANNABLE);
    }

    private interface PyTask { String run(); }

    private void runPy(PyTask task) {
        new Thread(() -> {
            String result;
            try {
                result = task.run();
            } catch (Exception e) {
                result = "ERROR: " + e.getMessage();
            }
            String r = result;
            runOnUiThread(() -> showResult(r));
        }).start();
    }
}
