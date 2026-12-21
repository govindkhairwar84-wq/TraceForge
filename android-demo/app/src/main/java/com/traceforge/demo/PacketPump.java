package com.traceforge.demo;

import android.net.VpnService;
import java.io.FileDescriptor;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.io.BufferedInputStream;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * Minimal IPv4/TCP stream forwarder for the TUN interface.
 *
 * Scope (Phase 1, deliberately small): IPv4 + TCP only. UDP/QUIC,
 * IPv6, and IP fragmentation are out of scope and dropped.
 * Each 4-tuple flow gets one protected socket; payload bytes are
 * relayed both ways. Replies are written back into the TUN with a
 * hand-built IPv4/TCP header (checksum computed here). This is a
 * stream forwarder, not a general TCP stack: it assumes in-order
 * delivery from Android's TUN (the kernel side handles
 * retransmission to the app).
 *
 * HTTPS/HTTP interception (Phase 1 Part 2): flows to port 80/443
 * are routed through the embedded pyproxy via an HTTP CONNECT
 * handshake (CONNECT host:port, then raw TLS/plain bytes relayed).
 * Other ports go direct. If the proxy is down, HTTPS flows fail
 * closed (dropped) rather than leaking around the recorder.
 */
public class PacketPump {
    private static final int MAX_PACKET = 65535;
    private static final String PROXY_HOST = "127.0.0.1";
    private static final int PROXY_PORT = 18081;

    private final VpnService vpn;
    private final boolean interceptHttp;
    private final ExecutorService pool = Executors.newCachedThreadPool(r -> {
        Thread t = new Thread(r, "tf-flow");
        t.setDaemon(true);
        return t;
    });
    private final Map<String, Flow> flows = new ConcurrentHashMap<>();
    private volatile boolean running = false;
    private volatile long forwardedBytes = 0;
    private volatile int droppedPackets = 0;

    public PacketPump(VpnService vpn) {
        this(vpn, true);
    }

    public PacketPump(VpnService vpn, boolean interceptHttp) {
        this.vpn = vpn;
        this.interceptHttp = interceptHttp;
    }

    private boolean shouldIntercept(int dstPort) {
        return interceptHttp && (dstPort == 80 || dstPort == 443);
    }

    public boolean isRunning() { return running; }
    public long forwardedBytes() { return forwardedBytes; }
    public int droppedPackets() { return droppedPackets; }
    public int activeFlows() { return flows.size(); }

    public void stop() {
        running = false;
        for (Flow f : flows.values()) {
            f.closeQuietly();
        }
        flows.clear();
        pool.shutdownNow();
    }

    private static final class Flow {
        final String key;
        final InetAddress srcIp;
        final int srcPort;
        final InetAddress dstIp;
        final int dstPort;
        final Socket sock;
        final OutputStream toNet;
        int clientSeq;      // next expected seq is tracked loosely
        Thread reader;

        Flow(String key, InetAddress srcIp, int srcPort,
             InetAddress dstIp, int dstPort, Socket sock) throws IOException {
            this.key = key;
            this.srcIp = srcIp;
            this.srcPort = srcPort;
            this.dstIp = dstIp;
            this.dstPort = dstPort;
            this.sock = sock;
            this.toNet = sock.getOutputStream();
        }

        void closeQuietly() {
            try { sock.close(); } catch (Exception ignored) {}
        }
    }

    /** Run the blocking read loop on the calling thread. */
    public void run(FileDescriptor tunFd, FileOutputStream tunOut) {
        running = true;
        byte[] buf = new byte[MAX_PACKET];
        try (InputStream in = new FileInputStream(tunFd)) {
            while (running) {
                int n = in.read(buf);
                if (n < 0) break;
                if (n < 20) { droppedPackets++; continue; }
                handlePacket(buf, n, tunOut);
            }
        } catch (IOException ignored) {
            // TUN closed by onRevoke/stop: exit quietly.
        } finally {
            running = false;
            stop();
        }
    }

    private void handlePacket(byte[] pkt, int len, FileOutputStream tunOut) {
        try {
            int version = (pkt[0] & 0xF0) >>> 4;
            if (version != 4) { droppedPackets++; return; }
            int ihl = (pkt[0] & 0x0F) * 4;
            if (ihl < 20 || len < ihl + 20) { droppedPackets++; return; }
            int totalLen = ((pkt[2] & 0xFF) << 8) | (pkt[3] & 0xFF);
            if (totalLen < ihl || totalLen > len) totalLen = len;
            int protocol = pkt[9] & 0xFF;
            if (protocol != 6) { droppedPackets++; return; } // TCP only

            InetAddress srcIp = Inet4Address.getByAddress(
                new byte[]{pkt[12], pkt[13], pkt[14], pkt[15]});
            InetAddress dstIp = Inet4Address.getByAddress(
                new byte[]{pkt[16], pkt[17], pkt[18], pkt[19]});

            int tcpOff = ihl;
            int srcPort = ((pkt[tcpOff] & 0xFF) << 8) | (pkt[tcpOff + 1] & 0xFF);
            int dstPort = ((pkt[tcpOff + 2] & 0xFF) << 8) | (pkt[tcpOff + 3] & 0xFF);
            int seq = read32(pkt, tcpOff + 4);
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
                Flow f = flows.remove(key);
                if (f != null) f.closeQuietly();
                return;
            }

            Flow flow = flows.get(key);
            if (flow == null) {
                if (!syn && payloadLen == 0) { droppedPackets++; return; }
                flow = openFlow(key, srcIp, srcPort, dstIp, dstPort, tunOut);
                if (flow == null) { droppedPackets++; return; }
            }
            flow.clientSeq = seq;

            if (payloadLen > 0) {
                synchronized (flow) {
                    flow.toNet.write(pkt, payloadOff, payloadLen);
                    flow.toNet.flush();
                }
                forwardedBytes += payloadLen;
            }
            if (fin) {
                try { flow.sock.shutdownOutput(); } catch (Exception ignored) {}
            }
        } catch (Exception e) {
            droppedPackets++;
        }
    }

    private Flow openFlow(String key, InetAddress srcIp, int srcPort,
                          InetAddress dstIp, int dstPort, FileOutputStream tunOut) {
        if (shouldIntercept(dstPort)) {
            return openProxiedFlow(key, srcIp, srcPort, dstIp, dstPort, tunOut);
        }
        Socket sock = new Socket();
        try {
            if (!vpn.protect(sock)) {
                sock.close();
                return null;
            }
            sock.connect(new InetSocketAddress(dstIp, dstPort), 10000);
            sock.setTcpNoDelay(true);
            Flow flow = new Flow(key, srcIp, srcPort, dstIp, dstPort, sock);
            flows.put(key, flow);
            flow.reader = new Thread(() -> readerLoop(flow, tunOut), "tf-reader");
            flow.reader.setDaemon(true);
            flow.reader.start();
            return flow;
        } catch (IOException e) {
            try { sock.close(); } catch (Exception ignored) {}
            return null;
        }
    }

    /**
     * Route one flow through the embedded pyproxy: protected socket to
     * 127.0.0.1:18081, send `CONNECT host:port`, expect 200, then relay
     * raw bytes (TLS for 443, plain HTTP for 80) both ways. The
     * recorder therefore sees decrypted HTTP(S) exactly like the
     * desktop mitmproxy path. Fails closed if the proxy is down.
     */
    private Flow openProxiedFlow(String key, InetAddress srcIp, int srcPort,
                                 InetAddress dstIp, int dstPort, FileOutputStream tunOut) {
        Socket sock = new Socket();
        try {
            if (!vpn.protect(sock)) {
                sock.close();
                return null;
            }
            sock.connect(new InetSocketAddress(PROXY_HOST, PROXY_PORT), 5000);
            sock.setTcpNoDelay(true);
            String host = dstIp.getHostAddress();
            String req = "CONNECT " + host + ":" + dstPort + " HTTP/1.1\r\n"
                + "Host: " + host + ":" + dstPort + "\r\n\r\n";
            OutputStream out = sock.getOutputStream();
            out.write(req.getBytes(StandardCharsets.US_ASCII));
            out.flush();
            // Read the CONNECT response line (must be 200).
            InputStream in = new BufferedInputStream(sock.getInputStream());
            String statusLine = readLine(in);
            if (statusLine == null || !statusLine.contains(" 200")) {
                sock.close();
                droppedPackets++;
                return null;
            }
            // Drain remaining response headers up to the blank line.
            String line;
            while ((line = readLine(in)) != null && !line.isEmpty()) {
                // discard
            }
            Flow flow = new Flow(key, srcIp, srcPort, dstIp, dstPort, sock);
            flows.put(key, flow);
            flow.reader = new Thread(() -> readerLoop(flow, tunOut, in), "tf-reader-proxy");
            flow.reader.setDaemon(true);
            flow.reader.start();
            return flow;
        } catch (IOException e) {
            try { sock.close(); } catch (Exception ignored) {}
            droppedPackets++;
            return null;
        }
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
        int serverSeq = 1000;
        try {
            int n;
            while ((n = in.read(buf)) > 0) {
                byte[] packet = buildTcpPacket(flow, serverSeq, flow.clientSeq, buf, 0, n);
                synchronized (tunOut) {
                    tunOut.write(packet);
                    tunOut.flush();
                }
                serverSeq += n;
                forwardedBytes += n;
            }
        } catch (IOException ignored) {
            // peer closed: fall through, remove flow below
        } finally {
            flows.remove(flow.key, flow);
            flow.closeQuietly();
        }
    }

    // -- IPv4/TCP packet building (server -> client replies) ------------- #

    private static int read32(byte[] b, int off) {
        return ((b[off] & 0xFF) << 24) | ((b[off + 1] & 0xFF) << 16)
            | ((b[off + 2] & 0xFF) << 8) | (b[off + 3] & 0xFF);
    }

    private byte[] buildTcpPacket(Flow flow, int seq, int ack,
                                  byte[] data, int off, int len) {
        int tcpLen = 20 + len;
        int totalLen = 20 + tcpLen;
        byte[] pkt = new byte[totalLen];
        // IPv4 header
        pkt[0] = 0x45;
        pkt[2] = (byte) (totalLen >> 8);
        pkt[3] = (byte) totalLen;
        pkt[8] = 64;              // TTL
        pkt[9] = 6;               // TCP
        byte[] src = flow.dstIp.getAddress();
        byte[] dst = flow.srcIp.getAddress();
        System.arraycopy(src, 0, pkt, 12, 4);
        System.arraycopy(dst, 0, pkt, 16, 4);
        int ipChk = checksum(pkt, 0, 20);
        pkt[10] = (byte) (ipChk >> 8);
        pkt[11] = (byte) ipChk;
        // TCP header (server -> client)
        int t = 20;
        pkt[t] = (byte) (flow.dstPort >> 8);
        pkt[t + 1] = (byte) flow.dstPort;
        pkt[t + 2] = (byte) (flow.srcPort >> 8);
        pkt[t + 3] = (byte) flow.srcPort;
        pkt[t + 4] = (byte) (seq >>> 24);
        pkt[t + 5] = (byte) (seq >>> 16);
        pkt[t + 6] = (byte) (seq >>> 8);
        pkt[t + 7] = (byte) seq;
        pkt[t + 8] = (byte) (ack >>> 24);
        pkt[t + 9] = (byte) (ack >>> 16);
        pkt[t + 10] = (byte) (ack >>> 8);
        pkt[t + 11] = (byte) ack;
        pkt[t + 12] = 0x50;       // data offset = 5 words
        pkt[t + 13] = 0x18;       // PSH + ACK
        pkt[t + 14] = (byte) 0x40; // window 16384
        pkt[t + 15] = 0;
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
