package com.traceforge.demo;

import android.content.Intent;
import android.net.Uri;
import android.os.Bundle;
import android.text.SpannableString;
import android.text.Spanned;
import android.text.method.LinkMovementMethod;
import android.text.style.ClickableSpan;
import android.view.View;
import android.widget.Button;
import android.widget.TextView;
import androidx.activity.result.ActivityResultLauncher;
import androidx.activity.result.contract.ActivityResultContracts;
import androidx.appcompat.app.AppCompatActivity;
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
        output = findViewById(R.id.output);
        output.setMovementMethod(LinkMovementMethod.getInstance());
        Button demoBtn = findViewById(R.id.inspectBtn);
        demoBtn.setOnClickListener(v -> runPy(() -> {
            return Python.getInstance().getModule("cassetteagent")
                .callAttr("inspect_demo").toString();
        }));
        Button pickBtn = findViewById(R.id.pickBtn);
        pickBtn.setOnClickListener(v -> {
            Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT);
            intent.addCategory(Intent.CATEGORY_OPENABLE);
            intent.setType("*/*");
            picker.launch(intent);
        });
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
                result = Python.getInstance().getModule("cassetteagent")
                    .callAttr("inspect_wal", currentPath, -1).toString();
            } catch (Exception e) {
                result = "ERROR: " + e.getMessage();
            }
            String r = result;
            runOnUiThread(() -> showResult(r));
        }).start();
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
