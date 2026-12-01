package com.orbitagents;

import android.app.Activity;
import android.content.Intent;
import android.content.SharedPreferences;
import android.net.Uri;
import android.os.Bundle;
import android.text.InputType;
import android.view.Menu;
import android.view.MenuItem;
import android.view.ViewGroup;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.TextView;

/**
 * The whole app: a pairing screen, then a WebView showing the station that runs on your PC.
 * All the real work (agents, models, your files) stays on the PC; this is a window onto it.
 */
public class MainActivity extends Activity {
    private static final int PICK_FILE = 1;

    private SharedPreferences prefs;
    private WebView web;
    private Pairing pairing;
    private ValueCallback<Uri[]> pendingUpload;

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        prefs = getSharedPreferences("orbit", MODE_PRIVATE);
        try {
            showStation(Pairing.parse(prefs.getString("address", ""), prefs.getString("code", "")));
        } catch (IllegalArgumentException firstRun) {
            showPairing(null);
        }
    }

    private void showPairing(String error) {
        int pad = (int) (24 * getResources().getDisplayMetrics().density);
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(pad, pad, pad, pad);

        TextView help = new TextView(this);
        help.setText("On your PC, open Orbit Agents, go to Settings → Phone access and turn it on. "
                + "Enter the address and code it shows. Your phone must be on the same Wi-Fi.");
        EditText address = field("Address, like 192.168.1.5:8765", prefs.getString("address", ""));
        address.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        EditText code = field("Code, like ABCDE-FGHJK", prefs.getString("code", ""));
        code.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_CAP_CHARACTERS);
        TextView err = new TextView(this);
        err.setTextColor(0xFFF26A5C);
        if (error != null) err.setText(error);
        Button connect = new Button(this);
        connect.setText("Connect");
        connect.setOnClickListener(v -> {
            try {
                Pairing p = Pairing.parse(address.getText().toString(), code.getText().toString());
                prefs.edit().putString("address", address.getText().toString().trim())
                        .putString("code", p.code).apply();
                showStation(p);
            } catch (IllegalArgumentException e) {
                err.setText(e.getMessage());
            }
        });

        box.addView(help);
        box.addView(address);
        box.addView(code);
        box.addView(connect);
        box.addView(err);
        if (web != null) {
            web.destroy();
            web = null;
        }
        setContentView(box);
    }

    private EditText field(String hint, String value) {
        EditText e = new EditText(this);
        e.setHint(hint);
        e.setText(value);
        e.setSingleLine(true);
        return e;
    }

    private void showStation(Pairing p) {
        pairing = p;
        if (web != null) web.destroy();
        web = new WebView(this);
        web.getSettings().setJavaScriptEnabled(true); // the station UI is a JavaScript app
        web.getSettings().setDomStorageEnabled(true);
        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest req) {
                String url = req.getUrl().toString();
                if (pairing.isStation(url)) return false; // stay in the app
                if (url.startsWith("http://") || url.startsWith("https://")) {
                    startActivity(new Intent(Intent.ACTION_VIEW, req.getUrl()));
                }
                return true; // never load other sites (or other schemes) inside the app
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest req, WebResourceError error) {
                if (req.isForMainFrame()) {
                    view.post(() -> showPairing("Couldn't reach Orbit at " + pairing.origin() + ". Is it running on your PC with "
                            + "Phone access on, and is your phone on the same Wi-Fi?"));
                }
            }
        });
        web.setWebChromeClient(new WebChromeClient() {
            @Override // lets "Upload resume (PDF)" open the phone's file picker
            public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback, FileChooserParams params) {
                if (pendingUpload != null) pendingUpload.onReceiveValue(null);
                pendingUpload = callback;
                try {
                    startActivityForResult(params.createIntent(), PICK_FILE);
                } catch (Exception e) {
                    pendingUpload = null;
                    return false;
                }
                return true;
            }
        });
        setContentView(web, new ViewGroup.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        web.loadUrl(p.pairUrl()); // pairs (sets the cookie) every launch, then redirects to the station
    }

    @Override
    protected void onActivityResult(int request, int result, Intent data) {
        if (request == PICK_FILE && pendingUpload != null) {
            pendingUpload.onReceiveValue(WebChromeClient.FileChooserParams.parseResult(result, data));
            pendingUpload = null;
        }
    }

    @Override
    public boolean onCreateOptionsMenu(Menu menu) {
        menu.add(0, 1, 0, "Reload");
        menu.add(0, 2, 0, "Change PC or code");
        return true;
    }

    @Override
    public boolean onOptionsItemSelected(MenuItem item) {
        if (item.getItemId() == 1 && pairing != null) showStation(pairing);
        else if (item.getItemId() == 2) showPairing(null);
        return true;
    }

    @Override
    public void onBackPressed() {
        if (web != null && web.canGoBack()) web.goBack();
        else super.onBackPressed();
    }
}
