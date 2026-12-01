package com.orbitagents;

import java.net.URI;
import java.net.URLEncoder;
import java.io.UnsupportedEncodingException;

/** Turns what you type (address + code, or a pasted pairing link) into the link the PC expects. Plain Java so it can be unit tested. */
public final class Pairing {
    public static final int DEFAULT_PORT = 8765;

    public final String host;
    public final int port;
    public final String code;

    private Pairing(String host, int port, String code) {
        this.host = host;
        this.port = port;
        this.code = code;
    }

    /** address: "192.168.1.5", "192.168.1.5:8765" or "http://192.168.1.5:8765/pair?code=ABCDE-FGHJK" (then code may be blank). */
    public static Pairing parse(String address, String code) {
        String a = address == null ? "" : address.trim();
        String c = code == null ? "" : code.trim();
        if (a.isEmpty()) throw new IllegalArgumentException("Enter the address shown in Orbit's Settings on your PC.");
        URI uri;
        try {
            uri = URI.create(a.contains("://") ? a : "http://" + a);
        } catch (IllegalArgumentException e) {
            throw new IllegalArgumentException("That address doesn't look right. It should look like 192.168.1.5:8765");
        }
        if (uri.getHost() == null) throw new IllegalArgumentException("That address doesn't look right. It should look like 192.168.1.5:8765");
        if (c.isEmpty() && uri.getQuery() != null) {
            for (String part : uri.getQuery().split("&")) {
                if (part.startsWith("code=")) c = part.substring(5);
            }
        }
        if (c.isEmpty()) throw new IllegalArgumentException("Enter the pairing code shown next to the address.");
        return new Pairing(uri.getHost(), uri.getPort() == -1 ? DEFAULT_PORT : uri.getPort(), c);
    }

    public String origin() {
        return "http://" + host + ":" + port;
    }

    /** Visiting this sets the pairing cookie and redirects to the station. */
    public String pairUrl() {
        try {
            return origin() + "/pair?code=" + URLEncoder.encode(code, "UTF-8"); // Charset overload needs Android 13
        } catch (UnsupportedEncodingException e) {
            throw new AssertionError(e); // UTF-8 always exists
        }
    }

    /** Links to anywhere else (REU sites, applications) open in your normal browser. */
    public boolean isStation(String url) {
        try {
            URI u = URI.create(url);
            int p = u.getPort() == -1 ? 80 : u.getPort();
            return "http".equals(u.getScheme()) && host.equalsIgnoreCase(u.getHost()) && p == port;
        } catch (IllegalArgumentException e) {
            return false;
        }
    }
}
