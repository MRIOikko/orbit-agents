package com.orbitagents;

import static org.junit.Assert.*;

import org.junit.Test;

public class PairingTest {
    @Test
    public void addressAndCodeBuildThePairLink() {
        Pairing p = Pairing.parse(" 192.168.1.5 ", "ABCDE-FGHJK");
        assertEquals("http://192.168.1.5:8765/pair?code=ABCDE-FGHJK", p.pairUrl());
    }

    @Test
    public void customPortIsKept() {
        assertEquals("http://192.168.1.5:9000", Pairing.parse("192.168.1.5:9000", "X").origin());
    }

    @Test
    public void pastedLinkSuppliesTheCode() {
        Pairing p = Pairing.parse("http://10.0.0.7:8765/pair?code=ZPSX2-86S9Y", "");
        assertEquals("10.0.0.7", p.host);
        assertEquals("ZPSX2-86S9Y", p.code);
    }

    @Test
    public void missingPiecesAreExplained() {
        assertThrows(IllegalArgumentException.class, () -> Pairing.parse("", "ABC"));
        assertThrows(IllegalArgumentException.class, () -> Pairing.parse("192.168.1.5", ""));
        assertThrows(IllegalArgumentException.class, () -> Pairing.parse("not an address!", "ABC"));
    }

    @Test
    public void onlyTheStationStaysInTheApp() {
        Pairing p = Pairing.parse("192.168.1.5", "C");
        assertTrue(p.isStation("http://192.168.1.5:8765/api/state"));
        assertFalse(p.isStation("https://www.nsf.gov/reu"));
        assertFalse(p.isStation("http://192.168.1.5:8000/"));
        assertFalse(p.isStation("file:///etc/passwd"));
    }
}
