package com.traceforge.demo;

import android.os.Bundle;
import android.widget.Button;
import android.widget.TextView;
import androidx.appcompat.app.AppCompatActivity;
import com.chaquo.python.PyObject;
import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;

public class MainActivity extends AppCompatActivity {
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_main);
        if (!Python.isStarted()) {
            Python.start(new AndroidPlatform(this));
        }
        TextView output = findViewById(R.id.output);
        Button btn = findViewById(R.id.inspectBtn);
        btn.setOnClickListener(v -> {
            new Thread(() -> {
                String result;
                try {
                    PyObject py = Python.getInstance().getModule("cassetteagent");
                    result = py.callAttr("inspect_demo").toString();
                } catch (Exception e) {
                    result = "ERROR: " + e.getMessage();
                }
                String r = result;
                runOnUiThread(() -> output.setText(r));
            }).start();
        });
    }
}
