package com.traceforge.demo;

import android.content.Intent;
import android.content.SharedPreferences;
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
        output.setMovementMethod(LinkMovementMethod.getInstance());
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
        Button exportBtn = findViewById(R.id.exportBtn);
        exportBtn.setOnClickListener(v -> exportReport());
        Button recentBtn = findViewById(R.id.recentBtn);
        recentBtn.setOnClickListener(v -> {
            String saved = prefs.getString("last_wal", null);
            if (saved == null || !new File(saved).exists()) {
                Toast.makeText(this, "No recent WAL yet — pick a file first",
                    Toast.LENGTH_SHORT).show();
                return;
            }
            currentPath = saved;
            currentName = new File(saved).getName();
            runPy(() -> Python.getInstance().getModule("cassetteagent")
                .callAttr("inspect_wal", currentPath, -1).toString());
        });
        Button downloadsBtn = findViewById(R.id.downloadsBtn);
        downloadsBtn.setOnClickListener(v -> listDownloads());
        Button searchBtn = findViewById(R.id.searchBtn);
        searchBtn.setOnClickListener(v -> searchWal());
        Button shareBtn = findViewById(R.id.shareBtn);
        shareBtn.setOnClickListener(v -> shareReport());
        Button statsBtn = findViewById(R.id.statsBtn);
        statsBtn.setOnClickListener(v -> {
            if (currentPath == null) {
                Toast.makeText(this, "Pick a WAL file first", Toast.LENGTH_SHORT).show();
                return;
            }
            runPy(() -> Python.getInstance().getModule("cassetteagent")
                .callAttr("wal_stats", currentPath).toString());
        });
        Button replayBtn = findViewById(R.id.replayBtn);
        replayBtn.setOnClickListener(v -> replayCheck());
        String saved = prefs.getString("last_wal", null);
        if (saved != null) {
            recentBtn.setText("Open recent: " + new File(saved).getName());
        }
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
                prefs.edit().putString("last_wal", currentPath).apply();
                Button recentBtn = findViewById(R.id.recentBtn);
                recentBtn.setText("Open recent: " + currentName);
                result = Python.getInstance().getModule("cassetteagent")
                    .callAttr("inspect_wal", currentPath, -1).toString();
            } catch (Exception e) {
                result = "ERROR: " + e.getMessage();
            }
            String r = result;
            runOnUiThread(() -> showResult(r));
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
                if (names != null) {
                    for (Object n : names.asList()) {
                        sb.append("- ").append(String.valueOf(n)).append("\n");
                    }
                }
                if (sb.length() <= 22) {
                    sb.append("(none found)");
                }
                result = sb.toString();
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

    private void showResult(String text) {
        // Make "#N" entry headers clickable to load details.
        SpannableString sp = new SpannableString(text);
        Matcher m = Pattern.compile("(?m)^(>>|  )#(\\d+)\\s").matcher(text);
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
