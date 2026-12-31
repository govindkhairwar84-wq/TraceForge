package com.traceforge.demo;

import android.net.VpnService;
import android.util.Log;
import java.io.BufferedInputStream;
import java.io.FileDescriptor;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.DatagramPacket;
import java.net.DatagramSocket;
import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.net.SocketTimeoutException;
import java.nio.charset.StandardCharsets;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * Minimal userspace IPv4+TCP forwarder for the TUN interface.
 *
 * This is a stream forwarder, not a full TCP stack:
 * <ul>
 *   <li>We actively answer the client's SYN with SYN-ACK (seq 1000)
 *       so the client OS completes its handshake and sends payload.</li>
 *   <li>Replies carry seq=serverSeq and ack=next expected client byte
 *       (SYN consumes 1, each payload byte 1, FIN 1), all unsigned
 *       32-bit arithmetic via int overflow.</li>
 *   <li>Retransmitted SYN gets a fresh SYN-ACK; pure ACKs are ignored;
 *       upstream-open failures get RST+ACK so apps fail fast.</li>
 *   <li>DNS (UDP/53) is forwarded direct via protected sockets;
 *       replies are spoofed to appear from the originally asked
 *       server. Other UDP (QUIC/HTTP3) and IPv6 are dropped.</li>
 * </ul>
 *
 * HTTPS/HTTP interception (Phase 1 Part 2): flows to port 80/443 for
 * allowlisted hosts are routed through the embedded pyproxy via an
 * HTTP CONNECT handshake, awaited BEFORE any payload byte is
 * forwarded (payload is buffered meanwhile). Proxy reply not 200 or
 * proxy down = fail closed. All other TCP goes direct.
 */
public class PacketPump {
    private static final String TAG = "tf-pump";
    /** Result of the O_NONBLOCK fcntl attempt; shown by the stop watchdog. */
    public static volatile boolean nonblockingOk = false;
    /** Set when the TUN read loop has actually exited (diagnostics). */
    public static volatile boolean readLoopExited = false;
    private static final int MAX_PACKET = 65535;
    private static final String PROXY_HOST = "127.0.0.1";
    private static final int PROXY_PORT = 18081;
    private static final int SERVER_ISN = 1000;
    /** Max TCP payload per segment so IP+TCP headers stay under typical TUN MTU ~1500. */
    private static final int MAX_TCP_PAYLOAD = 1400;
    private static final int FIN = 0x01, ACK = 0x10;

    private final VpnService vpn;
    private final boolean interceptHttp;
    private final Set<String> allowedHosts;
    private final ExecutorService pool = Executors.newCachedThreadPool(r -> {
        Thread t = new Thread(r, "tf-flow");
        t.setDaemon(true);
        return t;
    });
    private final Map<String, Flow> flows = new ConcurrentHashMap<>();
    private final Set<String> pendingConnects = ConcurrentHashMap.newKeySet();
    private final Map<String, DatagramSocket> udpSockets = new ConcurrentHashMap<>();
    private int ipIdCounter = 1;
    private volatile boolean running = false;
    private volatile boolean stopped = false;
    /** TUN read side, kept so stop() can close it and unblock read(). */
    private volatile InputStream tunIn;
    /** TUN write side, closed by stop() alongside tunIn. */
    private volatile FileOutputStream tunOutStream;
    private volatile long forwardedBytes = 0;
    private volatile int droppedPackets = 0;

    public PacketPump(VpnService vpn) {
        this(vpn, true, null);
    }

    public PacketPump(VpnService vpn, boolean interceptHttp) {
        this(vpn, interceptHttp, null);
    }

    public PacketPump(VpnService vpn, boolean interceptHttp, Set<String> allowedHosts) {
        this.vpn = vpn;
        this.interceptHttp = interceptHttp;
        this.allowedHosts = allowedHosts == null
            ? Collections.<String>emptySet()
            : new HashSet<>(allowedHosts);
    }

    /** Hosts whose HTTP(S) traffic is recorded; empty = record nothing. */
    public Set<String> allowedHosts() {
        return Collections.unmodifiableSet(allowedHosts);
    }

    private boolean hostAllowed(InetAddress dstIp) {
        if (allowedHosts.isEmpty()) return false;
        String host = dstIp.getHostAddress();
        for (String pat : allowedHosts) {
            String p = pat.trim().toLowerCase();
            if (p.equals("*")) return true;
            if (host.equalsIgnoreCase(p)) return true;
        }
        return false;
    }

    private boolean shouldIntercept(InetAddress dstIp, int dstPort) {
        return interceptHttp && (dstPort == 80 || dstPort == 443)
            && hostAllowed(dstIp);
    }

    public boolean isRunning() { return running; }
    public long forwardedBytes() { return forwardedBytes; }
    public int droppedPackets() { return droppedPackets; }
    public int activeFlows() { return flows.size(); }

    public void stop() {
        Log.i(TAG, "stop() called");
        running = false;
        stopped = true;
        // The read loop polls a non-blocking fd and sees `stopped`
        // within ~10ms (see run()). Closing the streams here too is
        // belt-and-braces: note a FileInputStream built from a
        // FileDescriptor is not the fd owner in libcore, so its
        // close() neither closes the raw fd nor signals a blocked
        // read — polling is the mechanism that actually exits.
        InputStream in = tunIn;
        if (in != null) {
            try { in.close(); } catch (Exception ignored) {}
        }
        FileOutputStream out = tunOutStream;
        if (out != null) {
            try { out.close(); } catch (Exception ignored) {}
        }
        for (Flow f : flows.values()) {
            synchronized (f) { f.closed = true; f.notifyAll(); }
            f.closeQuietly();
        }
        flows.clear();
        for (DatagramSocket s : udpSockets.values()) {
            try { s.close(); } catch (Exception ignored) {}
        }
        udpSockets.clear();
        pool.shutdownNow();
    }

    /**
     * Set O_NONBLOCK on the TUN fd via reflection on
     * android.system.Os.fcntlInt (F_GETFL=3 / F_SETFL=4): there is no
     * public SDK API for this, and Os has no setBlocking method.
     * Returns false (blocking reads, stop relies on close) if the
     * hidden-API reflection is denied on this Android version.
     */
    private static boolean trySetNonblocking(FileDescriptor fd) {
        try {
            Class<?> os = Class.forName("android.system.Os");
            java.lang.reflect.Method fcntl = os.getMethod("fcntlInt",
                FileDescriptor.class, int.class, int.class);
            Object cur = fcntl.invoke(null, fd, 3, 0);
            int flags = ((Number) cur).intValue();
            fcntl.invoke(null, fd, 4, flags | 2048); // F_SETFL, O_NONBLOCK
            Log.i(TAG, "TUN fd set non-blocking (flags=" + flags + ")");
            return true;
        } catch (Exception e) {
            Log.w(TAG, "fcntl O_NONBLOCK failed; reads stay blocking", e);
            return false;
        }
    }

    /** True if t (or a cause) is an EAGAIN from a non-blocking fd. */
    private static boolean isEagain(Throwable t) {
        while (t != null) {
            String m = t.getMessage();
            if (m != null && m.contains("EAGAIN")) return true;
            t = t.getCause();
        }
        return false;
    }

    private static void sleepQuietly(long ms) {
        try { Thread.sleep(ms); } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
    }

    /**
     * Write one IP packet to the TUN. The fd is non-blocking (see
     * run()), so a full kernel queue yields EAGAIN instead of
     * blocking: retry briefly instead of losing the packet.
     */
    private void writeTunPacket(FileOutputStream out, byte[] packet)
            throws IOException {
        // Sleep OUTSIDE the lock: holding it across EAGAIN retries
        // convoys every other flow's SYN-ACK/data writes behind one
        // stuck writer (seen live on device: google.com via VPN
        // succeeded in 0.25s while parallel example.com flows
        // stalled at connect/response). Each write() is one TUN
        // packet syscall, so releasing between attempts cannot
        // tear a packet.
        for (int attempt = 0; attempt < 600; attempt++) {
            try {
                synchronized (out) {
                    out.write(packet);
                    out.flush();
                }
                return;
            } catch (IOException e) {
                if (stopped || !isEagain(e)) throw e;
                sleepQuietly(5);
            }
        }
        throw new IOException("TUN write: EAGAIN after retries");
    }

    /**
     * Persist flow-level breadcrumbs (open ok/fail, reader exit
     * reason) to the same tfdebug prefs the service uses.
     * MainActivity shows service + flow events on next launch.
     */
    private void dbgFlow(String event) {
        try {
            android.content.SharedPreferences p = vpn.getSharedPreferences(
                "tfdebug", android.content.Context.MODE_PRIVATE);
            synchronized (PacketPump.class) {
                String prev = p.getString("flowevents", "");
                String combined = System.currentTimeMillis() + " " + event + "\n" + prev;
                if (combined.length() > 6000) combined = combined.substring(0, 6000);
                p.edit().putString("flowevents", combined).apply();
            }
        } catch (Exception ignored) {}
    }

    /** One sent segment kept for retransmission until acked. */
    private static final class Seg {
        final int seq;
        final byte[] data;
        long sentMs;
        Seg(int seq, byte[] data) {
            this.seq = seq;
            this.data = data;
            this.sentMs = System.currentTimeMillis();
        }
    }

    private static final class Flow {
        final String key;
        final InetAddress clientIp;   // original packet source (the app)
        final int clientPort;
        final InetAddress serverIp;   // original packet destination
        final int serverPort;
        final Socket sock;
        // Assigned after connect (see connectDirect/connectProxied):
        // getOutputStream() on an unconnected socket can throw.
        OutputStream toNet;
        /** Next client byte we expect (unsigned via int overflow). */
        int clientSeq;
        /** Client's SYN sequence number; SYN-ACK goes out only after upstream is ready. */
        int clientSynSeq;
        /** In-order client FIN seen (applied to upstream once connected). */
        boolean finReceived = false;
        /** Next server byte we will send. SYN consumes SERVER_ISN, so data starts at +1. */
        int serverSeq = SERVER_ISN + 1;
        /** Client advertised window (bytes), updated per packet. */
        int clientWindow = 65535;
        /** Highest server byte acked by the client (starts at first data seq). */
        int clientAck = SERVER_ISN + 1;
        /** Set when the flow is dead; wakes a reader waiting on window. */
        boolean closed = false;
        /** Sent segments not yet acked by the client (retransmit cache). */
        final ArrayDeque<Seg> unacked = new ArrayDeque<>();
        int dupAckCount = 0;
        boolean finSent = false;
        final List<byte[]> pending = new ArrayList<>(); // bytes held until upstream ready
        boolean ready = true; // false while connect/CONNECT is in flight
        boolean connecting = false; // true while background connect runs
        boolean synAckSent = false;
        Thread reader;

        Flow(String key, InetAddress clientIp, int clientPort,
             InetAddress serverIp, int serverPort, Socket sock) throws IOException {
            this.key = key;
            this.clientIp = clientIp;
            this.clientPort = clientPort;
            this.serverIp = serverIp;
            this.serverPort = serverPort;
            this.sock = sock;
            this.toNet = null; // lazy, set after connect
        }

        void closeQuietly() {
            try { sock.close(); } catch (Exception ignored) {}
        }
    }

    /** Run the blocking read loop on the calling thread. */
    public void run(FileDescriptor tunFd, FileOutputStream tunOut) {
        InputStream in = new FileInputStream(tunFd);
        tunIn = in;
        tunOutStream = tunOut;
        readLoopExited = false;
        // Non-blocking TUN fd + poll loop. Closing our FileInputStream
        // cannot unblock a thread parked in read(): streams built
        // from a FileDescriptor are not fd owners in libcore, so
        // close() never calls closeAndSignalBlockedThreads, and
        // Os.close(fd) from stop()'s thread likewise cannot wake a
        // tun read (the syscall keeps its own file reference, so the
        // TUN stayed alive and black-holed traffic after stop).
        // With O_NONBLOCK the read spins on EAGAIN and notices
        // `stopped` within ~10ms; the reader then exits and the
        // service closing the ParcelFileDescriptor tears the TUN down.
        nonblockingOk = trySetNonblocking(tunFd);
        if (stopped) {
            // stop() raced ahead of run(): do not enter the read loop
            // on an already-closed tunnel.
            stop();
            tunIn = null;
            tunOutStream = null;
            return;
        }
        running = true;
        byte[] buf = new byte[MAX_PACKET];
        try {
            while (!stopped) {
                int n;
                try {
                    n = in.read(buf);
                } catch (IOException e) {
                    if (stopped) break;
                    if (isEagain(e)) {
                        sleepQuietly(20);
                        continue;
                    }
                    break;
                }
                if (n < 0) break;
                if (n == 0) { sleepQuietly(20); continue; }
                if (n < 20) { droppedPackets++; continue; }
                handlePacket(buf, n, tunOut);
            }
        } finally {
            readLoopExited = true;
            Log.i(TAG, "TUN read loop exiting");
            running = false;
            stop();
            tunIn = null;
            tunOutStream = null;
        }
    }

    private void handlePacket(byte[] pkt, int len, FileOutputStream tunOut) {
        try {
            int version = (pkt[0] & 0xF0) >>> 4;
            if (version != 4) { droppedPackets++; return; }
            int ihl = (pkt[0] & 0x0F) * 4;
            if (ihl < 20 || len < ihl + 20) { droppedPackets++; return; }
            int totalLen = u16(pkt, 2);
            if (totalLen < ihl || totalLen > len) totalLen = len;
            int protocol = pkt[9] & 0xFF;

            InetAddress srcIp = Inet4Address.getByAddress(
                new byte[]{pkt[12], pkt[13], pkt[14], pkt[15]});
            InetAddress dstIp = Inet4Address.getByAddress(
                new byte[]{pkt[16], pkt[17], pkt[18], pkt[19]});

            if (protocol == 17) { // UDP: DNS (53) goes to 8.8.8.8 direct, rest dropped
                if (len >= ihl + 8) {
                    int sPort = u16(pkt, ihl);
                    int dPort = u16(pkt, ihl + 2);
                    if (dPort == 53) {
                        int udpLen = u16(pkt, ihl + 4);
                        int plen = udpLen - 8;
                        int poff = ihl + 8;
                        if (plen > 0 && poff + plen <= len) {
                            InetAddress dnsServer;
                            try {
                                dnsServer = Inet4Address.getByAddress(
                                    new byte[]{8, 8, 8, 8});
                            } catch (Exception e) {
                                dnsServer = dstIp;
                            }
                            forwardUdp(pkt, poff, plen, srcIp, sPort, dnsServer, 53, dstIp, tunOut);
                        }
                        return;
                    }
                }
                droppedPackets++;
                return;
            }
            if (protocol != 6) { droppedPackets++; return; } // TCP only (rest)

            int tcpOff = ihl;
            int srcPort = u16(pkt, tcpOff);
            int dstPort = u16(pkt, tcpOff + 2);
            int seq = read32(pkt, tcpOff + 4);
            int ackNum = read32(pkt, tcpOff + 8);
            int clientWindow = u16(pkt, tcpOff + 14);
            int dataOff = ((pkt[tcpOff + 12] & 0xF0) >>> 4) * 4;
            if (dataOff < 20) { droppedPackets++; return; }
            int flags = pkt[tcpOff + 13] & 0xFF;
            boolean syn = (flags & 0x02) != 0;
            boolean fin = (flags & 0x01) != 0;
            boolean rst = (flags & 0x04) != 0;

            int payloadOff = tcpOff + dataOff;
            int payloadLen = totalLen - payloadOff;
            if (payloadLen < 0) payloadLen = 0;

            String key = srcIp.getHostAddress() + ":" + srcPort
                + "->" + dstIp.getHostAddress() + ":" + dstPort;

            if (rst) {
                dbgFlow("client RST port=" + dstPort);
                Flow f = flows.remove(key);
                if (f != null) {
                    synchronized (f) { f.closed = true; f.notifyAll(); }
                    f.closeQuietly();
                }
                return;
            }

            Flow flow = flows.get(key);
            if (flow == null) {
                // (SYN breadcrumb removed in v0.53: it flooded the
                // prefs-backed flow log at SYN-storm rates; the
                // peekflow/directflow-created lines still mark the
                // start of every flow.)
                if (!syn && payloadLen == 0) { droppedPackets++; return; }
                // Never block the TUN read thread on connect(): a slow or
                // unreachable upstream would freeze DNS and every other
                // flow behind it. Connect happens on the worker pool;
                // SYN-ACK is sent from there once the flow is live, and
                // payload arriving meanwhile is buffered on the Flow.
                if (!pendingConnects.add(key)) {
                    return; // connect already in flight for this tuple
                }
                final String fkey = key;
                // SYN-ACK is deliberately NOT sent here: it goes out
                // from the connect thread once the upstream (or the
                // proxy CONNECT) is actually ready, so a client that
                // completes the handshake always has a live upstream
                // behind it, and failures get RST instead of a hang.
                final int synSeq = syn ? seq : seq - 1;
                pool.execute(() -> {
                    Flow opened = null;
                    try {
                        opened = openFlow(fkey, srcIp, srcPort, dstIp, dstPort, synSeq, tunOut);
                    } catch (Exception ignored) {
                        opened = null;
                    } finally {
                        pendingConnects.remove(fkey);
                    }
                    if (opened == null) {
                        sendRst(srcIp, srcPort, dstIp, dstPort, seq, tunOut);
                        droppedPackets++;
                    }
                });
                return;
            } else if (syn) {
                // Retransmitted SYN (our SYN-ACK may have been lost):
                // answer again — but only if the upstream is already
                // live. While connect is still in flight the SYN-ACK
                // goes out from the connect thread once ready.
                synchronized (flow) {
                    if (flow.synAckSent) {
                        sendSynAck(flow, seq, tunOut);
                    }
                }
                return;
            }
            // Remember the client's advertised window and how many of
            // our server bytes it has acked; wake the reader thread
            // if it is waiting on window (see readerLoop).
            flow.clientWindow = clientWindow;
            boolean doResend = false;
            synchronized (flow) {
                if (seqAfter(ackNum, flow.clientAck)) {
                    flow.clientAck = ackNum;
                    flow.dupAckCount = 0;
                    while (!flow.unacked.isEmpty()) {
                        Seg head = flow.unacked.peekFirst();
                        if (!seqAfter(head.seq + head.data.length,
                                flow.clientAck)) {
                            flow.unacked.pollFirst();
                        } else {
                            break;
                        }
                    }
                } else if (ackNum == flow.clientAck && payloadLen == 0) {
                    flow.dupAckCount++;
                }
                if (flow.dupAckCount >= 3) {
                    flow.dupAckCount = 0;
                    doResend = true;
                }
                flow.notifyAll();
            }
            if (doResend) {
                resendOldestUnacked(flow, tunOut);
            }
            // Pure ACK from the client (handshake completion / window
            // update): nothing to forward upstream.
            if (payloadLen == 0 && !fin) {
                return;
            }

            if (payloadLen > 0) {
                // Gate bytes on sequence space before they go upstream:
                // only bytes at/after the next expected byte are
                // forwarded. Retransmitted prefixes are trimmed or
                // dropped (duplicates corrupting TLS/HTTP was the main
                // HTTPS failure), and future out-of-order segments are
                // dropped — the dup-ACK below triggers fast retransmit
                // of the missing segment, which the client kernel then
                // resends in order.
                int overlap = flow.clientSeq - seq;
                int writeOff = 0;
                int writeLen = payloadLen;
                if (overlap >= payloadLen) {
                    writeLen = 0; // fully duplicate segment
                } else if (overlap > 0) {
                    writeOff = overlap; // trim already-received prefix
                    writeLen = payloadLen - overlap;
                } else if (overlap < 0) {
                    writeLen = 0; // gap ahead: drop, dup-ACK will repair
                }
                if (writeLen > 0) {
                    byte[] copy = new byte[writeLen];
                    System.arraycopy(pkt, payloadOff + writeOff, copy, 0, writeLen);
                    synchronized (flow) {
                        if (!flow.ready) {
                            // CONNECT handshake still in flight: buffer, do not
                            // write TLS/plain bytes to the proxy yet (that
                            // would corrupt the handshake and lose the bytes).
                            flow.pending.add(copy);
                        } else {
                            flow.toNet.write(copy);
                            flow.toNet.flush();
                            forwardedBytes += copy.length;
                        }
                    }
                    flow.clientSeq += writeLen;
                }
            }
            if (fin) {
                int finSeq = seq + payloadLen;
                if (finSeq == flow.clientSeq) {
                    // In-order FIN: half-close upstream (applied again
                    // after connect if it arrived early) and let FIN
                    // consume one sequence number for ACK consistency.
                    flow.finReceived = true;
                    try { flow.sock.shutdownOutput(); } catch (Exception ignored) {}
                    flow.clientSeq = finSeq + 1;
                }
                // else: FIN ahead of a gap (until retransmit arrives
                // in-order) or retransmit of an already-acked FIN.
            }
            // Standalone ACK for received client bytes (including
            // duplicate/gap segments): without it the client timer
            // retransmits, and those duplicates used to corrupt the
            // upstream stream. Only after SYN-ACK actually went out.
            {
                int ackSeq;
                int ackForReply;
                boolean sendAck;
                synchronized (flow) {
                    ackSeq = flow.serverSeq;
                    ackForReply = flow.clientSeq;
                    sendAck = flow.synAckSent;
                }
                if (sendAck) {
                    byte[] ackPkt = buildTcpPacket(flow, ackSeq, ackForReply,
                        new byte[0], 0, 0, ACK);
                    writeTunPacket(tunOut, ackPkt);
                }
            }
        } catch (Exception e) {
            droppedPackets++;
        }
    }

    /** True if a is strictly after b in unsigned 32-bit sequence space. */
    private static boolean seqAfter(int a, int b) {
        return (a - b) > 0;
    }

    /** Resend the oldest unacked segment (fast-retransmit / timeout). */
    private void resendOldestUnacked(Flow flow, FileOutputStream tunOut) {
        Seg seg;
        int ackSnap;
        synchronized (flow) {
            seg = flow.unacked.peekFirst();
            if (seg == null) return;
            seg.sentMs = System.currentTimeMillis();
            ackSnap = flow.clientSeq;
        }
        try {
            byte[] pkt = buildTcpPacket(flow, seg.seq, ackSnap,
                seg.data, 0, seg.data.length);
            writeTunPacket(tunOut, pkt);
            dbgFlow("resend port=" + flow.serverPort + " seq=" + seg.seq
                + " len=" + seg.data.length);
        } catch (Exception ignored) {}
    }

    private void resendIfStale(Flow flow, FileOutputStream tunOut) {
        Seg seg;
        synchronized (flow) {
            seg = flow.unacked.peekFirst();
        }
        if (seg != null && System.currentTimeMillis() - seg.sentMs > 300) {
            resendOldestUnacked(flow, tunOut);
        }
    }

    /** Connect upstream direct, flush buffered payload, start reader. */
    private boolean connectDirect(Flow flow, InetAddress dstIp, int dstPort,
                                  FileOutputStream tunOut) {
        Socket sock = flow.sock;
        try {
            sock.connect(new InetSocketAddress(dstIp, dstPort), 10000);
            sock.setTcpNoDelay(true);
            synchronized (flow) {
                flow.toNet = sock.getOutputStream();
                for (byte[] chunk : flow.pending) {
                    flow.toNet.write(chunk);
                    forwardedBytes += chunk.length;
                }
                flow.pending.clear();
                flow.toNet.flush();
                flow.ready = true;
                flow.connecting = false;
                if (flow.finReceived) {
                    try { sock.shutdownOutput(); } catch (Exception ignored) {}
                }
                if (!flow.synAckSent) {
                    sendSynAck(flow, flow.clientSynSeq, tunOut);
                    flow.synAckSent = true;
                }
            }
            try { sock.setSoTimeout(200); } catch (Exception ignored) {}
            dbgFlow("direct open ok port=" + dstPort);
            flow.reader = new Thread(() -> readerLoop(flow, tunOut), "tf-reader");
            flow.reader.setDaemon(true);
            flow.reader.start();
            return true;
        } catch (Exception e) {
            String em = e.getMessage();
            dbgFlow("direct open exc port=" + dstPort + " "
                + e.getClass().getSimpleName()
                + (em == null ? "" : " " + em.substring(0, Math.min(60, em.length()))));
            droppedPackets++;
            return false;
        }
    }

    /**
     * Connect through the embedded pyproxy with CONNECT to the given
     * host (real hostname from SNI/Host peek, so TLS SNI and the
     * MITM cert name match), flush buffered payload, start reader.
     * Fails closed if the proxy is down or rejects CONNECT.
     */
    private boolean connectProxied(Flow flow, String host, int dstPort,
                                   FileOutputStream tunOut) {
        Socket sock = flow.sock;
        try {
            sock.connect(new InetSocketAddress(PROXY_HOST, PROXY_PORT), 5000);
            sock.setTcpNoDelay(true);
            String req = "CONNECT " + host + ":" + dstPort + " HTTP/1.1\r\n"
                + "Host: " + host + ":" + dstPort + "\r\n\r\n";
            OutputStream out = sock.getOutputStream();
            out.write(req.getBytes(StandardCharsets.US_ASCII));
            out.flush();
            InputStream in = new BufferedInputStream(sock.getInputStream());
            String statusLine = readLine(in);
            if (statusLine == null || !statusLine.contains(" 200")) {
                throw new IOException("CONNECT rejected: " + statusLine);
            }
            String line;
            while ((line = readLine(in)) != null && !line.isEmpty()) {
                // discard remaining response headers
            }
            synchronized (flow) {
                flow.toNet = sock.getOutputStream();
                for (byte[] chunk : flow.pending) {
                    flow.toNet.write(chunk);
                    forwardedBytes += chunk.length;
                }
                flow.pending.clear();
                flow.toNet.flush();
                flow.ready = true;
                flow.connecting = false;
                if (flow.finReceived) {
                    try { sock.shutdownOutput(); } catch (Exception ignored) {}
                }
                if (!flow.synAckSent) {
                    sendSynAck(flow, flow.clientSynSeq, tunOut);
                    flow.synAckSent = true;
                }
            }
            try { sock.setSoTimeout(200); } catch (Exception ignored) {}
            dbgFlow("proxy open ok host=" + host);
            flow.reader = new Thread(() -> readerLoop(flow, tunOut, in), "tf-reader-proxy");
            flow.reader.setDaemon(true);
            flow.reader.start();
            return true;
        } catch (Exception e) {
            dbgFlow("proxy open exc host=" + host + " "
                + e.getClass().getSimpleName());
            droppedPackets++;
            return false;
        }
    }

    /** Allowlist check against a real hostname (SNI/Host), not an IP. */
    private boolean hostAllowedName(String hostname) {
        if (hostname == null || allowedHosts.isEmpty()) return false;
        String h = hostname.trim().toLowerCase(java.util.Locale.ROOT);
        for (String pat : allowedHosts) {
            String p = pat.trim().toLowerCase(java.util.Locale.ROOT);
            if (p.equals("*")) return true;
            if (h.equals(p)) return true;
            if (p.startsWith(".")) {
                if (h.endsWith(p)) return true;
            }
            if (p.startsWith("*.")) {
                if (h.endsWith(p.substring(1))) return true;
            }
        }
        return false;
    }

    /** Peek the destination hostname from buffered first-flight bytes. */
    private String peekHostname(Flow flow) {
        byte[] data;
        synchronized (flow) {
            int total = 0;
            for (byte[] c : flow.pending) total += c.length;
            if (total == 0) return null;
            data = new byte[Math.min(total, 16384)];
            int off = 0;
            for (byte[] c : flow.pending) {
                if (off >= data.length) break;
                int n = Math.min(c.length, data.length - off);
                System.arraycopy(c, 0, data, off, n);
                off += n;
            }
        }
        return flow.serverPort == 443 ? parseSni(data) : parseHostHeader(data);
    }

    private static String parseSni(byte[] d) {
        try {
            if (d.length < 5 || d[0] != 22) return null; // TLS handshake record
            int recLen = ((d[3] & 0xFF) << 8) | (d[4] & 0xFF);
            int end = Math.min(d.length, 5 + recLen);
            int p = 5;
            if (end - p < 4 || d[p] != 1) return null; // ClientHello
            p += 4 + 2 + 32; // len + version + random
            if (p >= end) return null;
            int sidLen = d[p++] & 0xFF;
            p += sidLen;
            if (p + 2 > end) return null;
            int csLen = ((d[p] & 0xFF) << 8) | (d[p + 1] & 0xFF);
            p += 2 + csLen;
            if (p >= end) return null;
            int compLen = d[p++] & 0xFF;
            p += compLen;
            if (p + 2 > end) return null;
            int extTotal = ((d[p] & 0xFF) << 8) | (d[p + 1] & 0xFF);
            p += 2;
            int extEnd = Math.min(end, p + extTotal);
            while (p + 4 <= extEnd) {
                int type = ((d[p] & 0xFF) << 8) | (d[p + 1] & 0xFF);
                int elen = ((d[p + 2] & 0xFF) << 8) | (d[p + 3] & 0xFF);
                p += 4;
                if (p + elen > extEnd) break;
                if (type == 0) { // server_name
                    int q = p;
                    if (q + 2 > extEnd) return null;
                    q += 2; // server_name list length
                    if (q >= extEnd) return null;
                    int nameType = d[q++] & 0xFF;
                    if (q + 2 > extEnd) return null;
                    int nameLen = ((d[q] & 0xFF) << 8) | (d[q + 1] & 0xFF);
                    q += 2;
                    if (nameType == 0 && q + nameLen <= extEnd) {
                        return new String(d, q, nameLen, StandardCharsets.US_ASCII);
                    }
                    return null;
                }
                p += elen;
            }
        } catch (Exception ignored) {}
        return null;
    }

    private static String parseHostHeader(byte[] d) {
        String s = new String(d, 0, Math.min(d.length, 8192),
            StandardCharsets.US_ASCII);
        String lower = s.toLowerCase(java.util.Locale.ROOT);
        int i = lower.indexOf("\nhost:");
        if (i < 0) return null;
        int start = i + 6;
        while (start < s.length()
                && (s.charAt(start) == ' ' || s.charAt(start) == '\t')) {
            start++;
        }
        int end = start;
        while (end < s.length() && s.charAt(end) != '\r' && s.charAt(end) != '\n') {
            end++;
        }
        String host = s.substring(start, end).trim();
        int colon = host.indexOf(':');
        if (colon >= 0) host = host.substring(0, colon);
        return host.isEmpty() ? null : host.toLowerCase(java.util.Locale.ROOT);
    }

    /**
     * 80/443 flows: SYN-ACK immediately so the client sends its first
     * flight, peek the hostname (TLS SNI / HTTP Host) from the
     * buffered bytes, then route via proxy (allowlisted hostname,
     * CONNECT with the real hostname) or direct. Payload arriving
     * meanwhile stays buffered on the Flow.
     */
    private Flow openPeekFlow(String key, InetAddress srcIp, int srcPort,
                              InetAddress dstIp, int dstPort, int clientSynSeq,
                              FileOutputStream tunOut) {
        Socket sock = new Socket();
        final Flow flow;
        try {
            // new Socket() has no native fd until bind/connect, and
            // protect() on an fd-less socket always returns false
            // (proven on device: every 443 flow died at protect).
            // Bind first (port 0 = any free) so protect() sees a
            // real descriptor, then protect, then connect.
            sock.bind(new InetSocketAddress(0));
            if (!vpn.protect(sock)) {
                dbgFlow("peek protect fail port=" + dstPort);
                sock.close();
                return null;
            }
            flow = new Flow(key, srcIp, srcPort, dstIp, dstPort, sock);
        } catch (IOException e) {
            String em = e.getMessage();
            dbgFlow("peek create exc port=" + dstPort + " "
                + e.getClass().getSimpleName()
                + (em == null ? "" : " " + em.substring(0, Math.min(60, em.length()))));
            try { sock.close(); } catch (Exception ignored) {}
            return null;
        }
        synchronized (flow) {
            flow.ready = false;
            flow.connecting = true;
            flow.clientSynSeq = clientSynSeq;
            flow.clientSeq = clientSynSeq + 1;
        }
        flows.put(key, flow);
        dbgFlow("peekflow created port=" + dstPort);
        sendSynAck(flow, flow.clientSynSeq, tunOut);
        synchronized (flow) {
            flow.synAckSent = true;
        }
        pool.execute(() -> {
            dbgFlow("peek thread start port=" + dstPort);
            long deadline = System.currentTimeMillis() + 2000;
            synchronized (flow) {
                while (flow.pending.isEmpty() && !flow.closed && !stopped
                        && System.currentTimeMillis() < deadline) {
                    try { flow.wait(20); } catch (InterruptedException e) {
                        Thread.currentThread().interrupt();
                        break;
                    }
                }
            }
            int pendBytes = 0;
            synchronized (flow) {
                for (byte[] c : flow.pending) pendBytes += c.length;
            }
            dbgFlow("peek woke port=" + dstPort + " pendingBytes=" + pendBytes);
            String hostname = peekHostname(flow);
            boolean proxied = hostAllowedName(hostname);
            dbgFlow("peek port=" + dstPort + " host="
                + (hostname == null ? "?" : hostname)
                + " -> " + (proxied ? "proxy" : "direct"));
            boolean ok = proxied
                ? connectProxied(flow, hostname, dstPort, tunOut)
                : connectDirect(flow, dstIp, dstPort, tunOut);
            if (!ok) {
                flows.remove(key, flow);
                synchronized (flow) { flow.closed = true; flow.notifyAll(); }
                flow.closeQuietly();
                sendRstSeq(flow.clientIp, flow.clientPort,
                    flow.serverIp, flow.serverPort,
                    flow.serverSeq, flow.clientSeq, tunOut);
            }
        });
        return flow;
    }

    private Flow openFlow(String key, InetAddress srcIp, int srcPort,
                          InetAddress dstIp, int dstPort, int clientSynSeq,
                          FileOutputStream tunOut) {
        if (dstPort == 80 || dstPort == 443) {
            return openPeekFlow(key, srcIp, srcPort, dstIp, dstPort, clientSynSeq, tunOut);
        }
        Socket sock = new Socket();
        final Flow flow;
        try {
            sock.bind(new InetSocketAddress(0)); // fd first, see openPeekFlow
            if (!vpn.protect(sock)) {
                sock.close();
                return null;
            }
            flow = new Flow(key, srcIp, srcPort, dstIp, dstPort, sock);
        } catch (IOException e) {
            String em = e.getMessage();
            dbgFlow("direct create exc port=" + dstPort + " "
                + e.getClass().getSimpleName()
                + (em == null ? "" : " " + em.substring(0, Math.min(60, em.length()))));
            try { sock.close(); } catch (Exception ignored) {}
            return null;
        }
        synchronized (flow) {
            flow.ready = false;
            flow.connecting = true;
            flow.clientSynSeq = clientSynSeq;
            flow.clientSeq = clientSynSeq + 1;
        }
        flows.put(key, flow);
        dbgFlow("directflow created port=" + dstPort);
        pool.execute(() -> {
            boolean ok = connectDirect(flow, dstIp, dstPort, tunOut);
            if (!ok) {
                flows.remove(key, flow);
                synchronized (flow) { flow.closed = true; flow.notifyAll(); }
                flow.closeQuietly();
                // Fail fast: client never got a SYN-ACK, RST it.
                sendRstSeq(flow.clientIp, flow.clientPort,
                    flow.serverIp, flow.serverPort,
                    0, flow.clientSynSeq + 1, tunOut);
            }
        });
        return flow;
    }


    // -- UDP (DNS) direct forwarding ------------------------------------- #

    private void forwardUdp(byte[] pkt, int off, int len,
                            InetAddress srcIp, int srcPort,
                            InetAddress dstIp, int dstPort,
                            InetAddress origDstIp, FileOutputStream tunOut) {
        String key = srcIp.getHostAddress() + ":" + srcPort
            + "->" + origDstIp.getHostAddress() + ":53/udp";
        DatagramSocket ds = udpSockets.get(key);
        if (ds == null) {
            try {
                ds = new DatagramSocket();
                if (!vpn.protect(ds)) {
                    ds.close();
                    droppedPackets++;
                    return;
                }
                ds.connect(dstIp, dstPort);
                ds.setSoTimeout(30000);
                udpSockets.put(key, ds);
                final DatagramSocket sockRef = ds;
                Thread t = new Thread(() -> udpReplyLoop(key, sockRef, srcIp, srcPort, origDstIp, dstPort, tunOut), "tf-udp-reply");
                t.setDaemon(true);
                t.start();
            } catch (IOException e) {
                droppedPackets++;
                return;
            }
        }
        try {
            byte[] copy = new byte[len];
            System.arraycopy(pkt, off, copy, 0, len);
            ds.send(new DatagramPacket(copy, len, dstIp, dstPort));
            forwardedBytes += len;
        } catch (IOException e) {
            droppedPackets++;
        }
    }

    private void udpReplyLoop(String key, DatagramSocket ds,
                              InetAddress srcIp, int srcPort,
                              InetAddress origDstIp, int origDstPort, FileOutputStream tunOut) {
        while (running && !ds.isClosed()) {
            try {
                // Fresh buffer per datagram: reusing one shared array
                // corrupts replies when queries arrive quickly.
                byte[] buf = new byte[65535];
                DatagramPacket reply = new DatagramPacket(buf, buf.length);
                ds.receive(reply);
                // Reply must appear to come from the DNS server the app
                // asked (origDstIp), even though we forwarded to 8.8.8.8.
                byte[] packet = buildUdpPacket(srcIp, srcPort, origDstIp, origDstPort,
                    reply.getData(), reply.getOffset(), reply.getLength());
                writeTunPacket(tunOut, packet);
                forwardedBytes += reply.getLength();
            } catch (IOException e) {
                break;
            }
        }
        udpSockets.remove(key, ds);
        try { ds.close(); } catch (Exception ignored) {}
    }

    private byte[] buildUdpPacket(InetAddress clientIp, int clientPort,
                                  InetAddress serverIp, int serverPort,
                                  byte[] data, int off, int len) {
        int udpLen = 8 + len;
        int totalLen = 20 + udpLen;
        byte[] pkt = new byte[totalLen];
        pkt[0] = 0x45;
        pkt[2] = (byte) (totalLen >> 8);
        pkt[3] = (byte) totalLen;
        int ipId;
        synchronized (this) {
            ipId = ipIdCounter++ & 0xFFFF;
            if (ipId == 0) ipId = ipIdCounter++ & 0xFFFF;
        }
        pkt[4] = (byte) (ipId >>> 8);
        pkt[5] = (byte) ipId;
        pkt[6] = 0x40; // DF flag
        pkt[7] = 0;
        pkt[8] = 64;
        pkt[9] = 17; // UDP
        // Reply goes server -> client (mirror of the query), like TCP.
        byte[] src = serverIp.getAddress();
        byte[] dst = clientIp.getAddress();
        System.arraycopy(src, 0, pkt, 12, 4);
        System.arraycopy(dst, 0, pkt, 16, 4);
        int ipChk = checksum(pkt, 0, 20);
        pkt[10] = (byte) (ipChk >> 8);
        pkt[11] = (byte) ipChk;
        int u = 20;
        pkt[u] = (byte) (serverPort >> 8);
        pkt[u + 1] = (byte) serverPort;
        pkt[u + 2] = (byte) (clientPort >> 8);
        pkt[u + 3] = (byte) clientPort;
        pkt[u + 4] = (byte) (udpLen >> 8);
        pkt[u + 5] = (byte) udpLen;
        System.arraycopy(data, off, pkt, u + 8, len);
        int udpChk = udpChecksum(src, dst, pkt, u, udpLen);
        pkt[u + 6] = (byte) (udpChk >> 8);
        pkt[u + 7] = (byte) udpChk;
        return pkt;
    }

    private static int udpChecksum(byte[] src, byte[] dst, byte[] pkt, int off, int len) {
        long sum = 0;
        sum += ((src[0] & 0xFF) << 8) | (src[1] & 0xFF);
        sum += ((src[2] & 0xFF) << 8) | (src[3] & 0xFF);
        sum += ((dst[0] & 0xFF) << 8) | (dst[1] & 0xFF);
        sum += ((dst[2] & 0xFF) << 8) | (dst[3] & 0xFF);
        sum += 17;
        sum += len;
        for (int i = 0; i + 1 < len; i += 2) {
            sum += ((pkt[off + i] & 0xFF) << 8) | (pkt[off + i + 1] & 0xFF);
        }
        if ((len & 1) == 1) {
            sum += (pkt[off + len - 1] & 0xFF) << 8;
        }
        while ((sum >> 16) != 0) {
            sum = (sum & 0xFFFF) + (sum >> 16);
        }
        int chk = (int) (~sum & 0xFFFF);
        return chk == 0 ? 0xFFFF : chk;
    }

    private static String readLine(InputStream in) throws IOException {
        StringBuilder sb = new StringBuilder();
        int c;
        boolean any = false;
        while ((c = in.read()) != -1) {
            any = true;
            if (c == '\n') break;
            if (c != '\r') sb.append((char) c);
            if (sb.length() > 8192) break;
        }
        return any ? sb.toString() : null;
    }

    private void readerLoop(Flow flow, FileOutputStream tunOut) {
        try {
            readerLoop(flow, tunOut, flow.sock.getInputStream());
        } catch (IOException ignored) {
            flows.remove(flow.key, flow);
            flow.closeQuietly();
        }
    }

    private void readerLoop(Flow flow, FileOutputStream tunOut, InputStream in) {
        byte[] buf = new byte[16384];
        try {
            while (true) {
                int n;
                try {
                    n = in.read(buf);
                } catch (SocketTimeoutException ste) {
                    // Upstream socket has a 200ms timeout: use idle
                    // polls to retransmit stale unacked segments.
                    resendIfStale(flow, tunOut);
                    continue;
                }
                if (n <= 0) break;
                // Split into MSS-sized segments so IP total stays under
                // the usual ~1500-byte TUN MTU (never one giant packet).
                int offset = 0;
                boolean aborted = false;
                while (offset < n && !aborted) {
                    int chunk = 0;
                    int ackNow;
                    int seqNow;
                    synchronized (flow) {
                        // Respect the client's advertised window: never
                        // send beyond what it has room for, or its kernel
                        // silently drops the segment and (with no
                        // retransmit buffer) the stream stalls — the
                        // classic HTTPS-hang symptom. Our SYN-ACK carries
                        // no window-scale option, so the client's window
                        // field is the raw byte count. handlePacket
                        // notifyAll()s on every ACK/window update.
                        while (!stopped && !flow.closed) {
                            int inFlight = flow.serverSeq - flow.clientAck;
                            int avail = flow.clientWindow - inFlight;
                            if (avail > 0) {
                                chunk = Math.min(MAX_TCP_PAYLOAD,
                                    Math.min(n - offset, avail));
                                break;
                            }
                            try { flow.wait(50); } catch (InterruptedException e) {
                                Thread.currentThread().interrupt();
                            }
                        }
                        if (stopped || flow.closed) {
                            aborted = true;
                        }
                        ackNow = flow.clientSeq;
                        seqNow = flow.serverSeq;
                    }
                    if (aborted) break;
                    byte[] packet = buildTcpPacket(flow, seqNow, ackNow,
                        buf, offset, chunk);
                    writeTunPacket(tunOut, packet);
                    synchronized (flow) {
                        flow.serverSeq += chunk;
                        flow.unacked.addLast(new Seg(seqNow,
                            java.util.Arrays.copyOfRange(buf, offset, offset + chunk)));
                        if (flow.unacked.size() > 512) {
                            flow.unacked.pollFirst();
                        }
                    }
                    forwardedBytes += chunk;
                    offset += chunk;
                }
                if (aborted) return;
            }
            // Upstream EOF: send FIN+ACK so the client sees a clean close.
            dbgFlow("reader EOF port=" + flow.serverPort);
            synchronized (flow) {
                if (!flow.finSent) {
                    byte[] finPkt = buildTcpPacket(flow, flow.serverSeq, flow.clientSeq,
                        new byte[0], 0, 0, FIN | ACK);
                    flow.serverSeq += 1;
                    flow.finSent = true;
                    writeTunPacket(tunOut, finPkt);
                }
            }
        } catch (IOException e) {
            // peer closed: fall through, remove flow below
            String msg = e.getMessage();
            dbgFlow("reader exc port=" + flow.serverPort + " "
                + e.getClass().getSimpleName()
                + (msg == null ? "" : " " + msg.substring(0, Math.min(60, msg.length()))));
        } finally {
            synchronized (flow) { flow.closed = true; flow.notifyAll(); }
            flows.remove(flow.key, flow);
            flow.closeQuietly();
        }
    }

    // -- IPv4/TCP packet building (server -> client replies) ------------- #

    private static int read32(byte[] b, int off) {
        return ((b[off] & 0xFF) << 24) | ((b[off + 1] & 0xFF) << 16)
            | ((b[off + 2] & 0xFF) << 8) | (b[off + 3] & 0xFF);
    }

    private static int u16(byte[] b, int off) {
        return ((b[off] & 0xFF) << 8) | (b[off + 1] & 0xFF);
    }

    /** SYN-ACK for a fresh flow: seq = serverIsn, ack = clientSeq + 1. */
    private void sendSynAck(Flow flow, int clientSynSeq, FileOutputStream tunOut) {
        try {
            byte[] pkt = buildTcpPacket(flow, SERVER_ISN, clientSynSeq + 1, new byte[0], 0, 0, 0x12);
            writeTunPacket(tunOut, pkt);
        } catch (IOException ignored) {}
    }

    /** RST with explicit packet seq/ack numbers. */
    private void sendRstSeq(InetAddress clientIp, int clientPort,
                            InetAddress serverIp, int serverPort,
                            int pktSeq, int ackNum, FileOutputStream tunOut) {
        try {
            Socket rs = new Socket();
            rs.bind(new InetSocketAddress(0));
            Flow tmp = new Flow("rst", clientIp, clientPort, serverIp, serverPort, rs);
            byte[] pkt = buildTcpPacket(tmp, pktSeq, ackNum, new byte[0], 0, 0, 0x14);
            writeTunPacket(tunOut, pkt);
        } catch (Exception ignored) {}
    }

    /** RST for a flow whose upstream could not be opened. */
    private void sendRst(InetAddress clientIp, int clientPort,
                         InetAddress serverIp, int serverPort,
                         int clientSeq, FileOutputStream tunOut) {
        try {
            Socket rs = new Socket();
            rs.bind(new InetSocketAddress(0));
            Flow tmp = new Flow("rst", clientIp, clientPort, serverIp, serverPort, rs);
            byte[] pkt = buildTcpPacket(tmp, 0, clientSeq + 1, new byte[0], 0, 0, 0x14);
            writeTunPacket(tunOut, pkt);
        } catch (Exception ignored) {}
    }

    private byte[] buildTcpPacket(Flow flow, int seq, int ack,
                                  byte[] data, int off, int len) {
        return buildTcpPacket(flow, seq, ack, data, off, len, 0x18);
    }

    private byte[] buildTcpPacket(Flow flow, int seq, int ack,
                                  byte[] data, int off, int len, int tcpFlags) {
        int tcpLen = 20 + len;
        int totalLen = 20 + tcpLen;
        byte[] pkt = new byte[totalLen];
        // IPv4 header
        pkt[0] = 0x45;
        pkt[2] = (byte) (totalLen >> 8);
        pkt[3] = (byte) totalLen;
        int ipId = (flow.serverSeq ^ flow.clientSeq) & 0xFFFF;
        pkt[4] = (byte) (ipId >>> 8);
        pkt[5] = (byte) ipId;
        pkt[6] = 0x40; // DF flag
        pkt[7] = 0;
        pkt[8] = 64;              // TTL
        pkt[9] = 6;               // TCP
        byte[] src = flow.serverIp.getAddress();
        byte[] dst = flow.clientIp.getAddress();
        System.arraycopy(src, 0, pkt, 12, 4);
        System.arraycopy(dst, 0, pkt, 16, 4);
        int ipChk = checksum(pkt, 0, 20);
        pkt[10] = (byte) (ipChk >> 8);
        pkt[11] = (byte) ipChk;
        // TCP header (server -> client)
        int t = 20;
        pkt[t] = (byte) (flow.serverPort >> 8);
        pkt[t + 1] = (byte) flow.serverPort;
        pkt[t + 2] = (byte) (flow.clientPort >> 8);
        pkt[t + 3] = (byte) flow.clientPort;
        pkt[t + 4] = (byte) (seq >>> 24);
        pkt[t + 5] = (byte) (seq >>> 16);
        pkt[t + 6] = (byte) (seq >>> 8);
        pkt[t + 7] = (byte) seq;
        pkt[t + 8] = (byte) (ack >>> 24);
        pkt[t + 9] = (byte) (ack >>> 16);
        pkt[t + 10] = (byte) (ack >>> 8);
        pkt[t + 11] = (byte) ack;
        pkt[t + 12] = 0x50;       // data offset = 5 words
        pkt[t + 13] = (byte) tcpFlags; // PSH+ACK data, SYN+ACK (0x12), RST+ACK (0x14)
        int win = 65535; // our advertised receive window (no scale option is ever sent)
        pkt[t + 14] = (byte) (win >>> 8); // advertised window (ours)
        pkt[t + 15] = (byte) win;
        System.arraycopy(data, off, pkt, t + 20, len);
        int tcpChk = tcpChecksum(src, dst, pkt, t, tcpLen);
        pkt[t + 16] = (byte) (tcpChk >> 8);
        pkt[t + 17] = (byte) tcpChk;
        return pkt;
    }

    private static int checksum(byte[] b, int off, int len) {
        long sum = 0;
        for (int i = 0; i + 1 < len; i += 2) {
            sum += ((b[off + i] & 0xFF) << 8) | (b[off + i + 1] & 0xFF);
        }
        if ((len & 1) == 1) {
            sum += (b[off + len - 1] & 0xFF) << 8;
        }
        while ((sum >> 16) != 0) {
            sum = (sum & 0xFFFF) + (sum >> 16);
        }
        return (int) (~sum & 0xFFFF);
    }

    private static int tcpChecksum(byte[] src, byte[] dst, byte[] pkt, int off, int len) {
        long sum = 0;
        sum += ((src[0] & 0xFF) << 8) | (src[1] & 0xFF);
        sum += ((src[2] & 0xFF) << 8) | (src[3] & 0xFF);
        sum += ((dst[0] & 0xFF) << 8) | (dst[1] & 0xFF);
        sum += ((dst[2] & 0xFF) << 8) | (dst[3] & 0xFF);
        sum += 6;      // protocol
        sum += len;    // TCP length
        for (int i = 0; i + 1 < len; i += 2) {
            sum += ((pkt[off + i] & 0xFF) << 8) | (pkt[off + i + 1] & 0xFF);
        }
        if ((len & 1) == 1) {
            sum += (pkt[off + len - 1] & 0xFF) << 8;
        }
        while ((sum >> 16) != 0) {
            sum = (sum & 0xFFFF) + (sum >> 16);
        }
        return (int) (~sum & 0xFFFF);
    }
}
