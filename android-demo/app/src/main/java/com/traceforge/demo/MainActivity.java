package com.traceforge.demo;

import android.content.Intent;
import android.net.Uri;
import android.os.Bundle;
import android.widget.Button;
import android.widget.TextView;
import androidx.activity.result.ActivityResultLauncher;
import androidx.activity.result.contract.ActivityResultContracts;
import androidx.appcompat.app.AppCompatActivity;
import com.chaquo.python.PyObject;
import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;
import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;

public class MainActivity extends AppCompatActivity {
    private TextView output;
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
        Button demoBtn = findViewById(R.id.inspectBtn);
        demoBtn.setOnClickListener(v -> runPython(() -> {
            PyObject py = Python.getInstance().getModule("cassetteagent");
            return py.callAttr("inspect_demo").toString();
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
                String path = tmp.getAbsolutePath();
                PyObject py = Python.getInstance().getModule("cassetteagent");
                result = py.callAttr("inspect_wal", path).toString();
                tmp.delete();
            } catch (Exception e) {
                result = "ERROR: " + e.getMessage();
            }
            String r = result;
            runOnUiThread(() -> output.setText(r));
        }).start();
    }

    private interface PyTask { String run(); }

    private void runPython(PyTask task) {
        new Thread(() -> {
            String result;
            try {
                result = task.run();
            } catch (Exception e) {
                result = "ERROR: " + e.getMessage();
            }
            String r = result;
            runOnUiThread(() -> output.setText(r));
        }).start();
    }
}
