import com.domovoi.app.calls.direct.NativeCalls;

/**
 * tests/dc_peer.c's raw mode, through the Android app's own JNI binding
 * (com.domovoi.app.calls.direct.NativeCalls, from the debug APK) over the
 * libdomovoi_calls.so the APK packages; tests/emulator.sh --jni runs it on
 * an emulator with app_process. Domovoi's own code: MIT.
 */
public class JniPeer {
  static byte[] unhex(String s) { byte[] b = new byte[s.length() / 2]; for (int i = 0; i < b.length; i++) b[i] = (byte) Integer.parseInt(s.substring(2 * i, 2 * i + 2), 16); return b; }
  static String hex(byte[] b) { StringBuilder s = new StringBuilder(); for (byte x : b) s.append(String.format("%02x", x & 0xff)); return s.toString(); }
  static void check(boolean c, String what) { if (!c) { System.out.println("{\"error\":\"" + what + "\"}"); System.exit(1); } }

  public static void main(String[] a) throws Exception {
    System.loadLibrary("domovoi_calls");
    String host = System.getenv("DC_PEER_HOUSE") != null ? System.getenv("DC_PEER_HOUSE") : "127.0.0.1";
    int housePort = Integer.parseInt(a[1]);
    byte[] callId = unhex(a[4]);
    check(NativeCalls.nativeApiVersion() == 1, "api");
    byte[] pub = new byte[32], sec = new byte[64], token = new byte[32], psk = new byte[32];
    check(NativeCalls.nativeKeypair(pub, sec) == 0, "keypair");
    check(NativeCalls.nativeRandom(token) == 0, "random");
    check(NativeCalls.nativeCallPsk(callId, unhex(a[5]), unhex(a[6]), psk) == 0, "psk");
    if (a.length > 9) psk = unhex(a[9]);
    int[] err = new int[1];
    long link = NativeCalls.nativeLinkNew(0, true, err);
    check(link != 0 && err[0] == 0, "linkNew");
    // the codec, alone
    long codec = NativeCalls.nativeOpusNew(err);
    byte[] pcm = new byte[640], pkt = new byte[400], out = new byte[640];
    int n0 = 0;
    for (int f = 0; f < 5; f++) {
      for (int i = 0; i < 320; i++) { short v = (short) (8000 * Math.sin(2 * Math.PI * 440 * (f * 320 + i) / 16000.0)); pcm[2 * i] = (byte) v; pcm[2 * i + 1] = (byte) (v >> 8); }
      n0 = NativeCalls.nativeOpusEncode(codec, pcm, pkt);
      check(n0 > 0 && NativeCalls.nativeOpusDecode(codec, pkt, n0, out) == 0, "opus");
    }
    check(NativeCalls.nativeOpusDecodeFec(codec, pkt, n0, out) == 0 && NativeCalls.nativeOpusConceal(codec, out) == 0, "fec/plc");
    check(NativeCalls.nativeOpusDecode(codec, pkt, 0, out) == NativeCalls.ERR_CODEC, "empty packet refused");
    check(NativeCalls.nativeLinkSend(link, pkt, 0, 10) == NativeCalls.ERR_STATE, "send before connect");
    check(NativeCalls.nativeLinkSend(link, pkt, Integer.MAX_VALUE, Integer.MAX_VALUE) == NativeCalls.ERR_INVALID
        && NativeCalls.nativeLinkSend(link, pkt, Integer.MAX_VALUE, 1) == NativeCalls.ERR_INVALID
        && NativeCalls.nativeLinkSend(link, pkt, 0x7fffff00, 0x200) == NativeCalls.ERR_INVALID, "send: off + len can't overflow");
    check(NativeCalls.nativeLinkRecv(link, new byte[1024], 0) == NativeCalls.ERR_TIMEOUT, "recv timeout");
    String[] own = NativeCalls.nativeLinkLocalAddresses(link);
    System.out.println("{\"pub\":\"" + hex(pub) + "\",\"token\":\"" + hex(token) + "\",\"port\":" + NativeCalls.nativeLinkPort(link)
        + ",\"psk\":\"" + hex(psk) + "\",\"version\":\"" + NativeCalls.nativeVersion() + " (JNI)\",\"own\":" + own.length + "}");
    System.out.flush();
    if (a[0].equals("stun")) {
      String m = NativeCalls.nativeLinkStun(link, host, housePort, 2500, err);
      String[] p = m == null ? new String[] {"0", "", "0"} : m.split("\\|");
      System.out.println("{\"stun\":" + err[0] + ",\"family\":" + p[0] + ",\"address\":\"" + p[1] + "\",\"port\":" + p[2] + "}");
      NativeCalls.nativeLinkFree(link);
      return;
    }
    int step = a[7].equals("punch") ? NativeCalls.STEP_PUNCH : NativeCalls.STEP_DIAL;
    int r = NativeCalls.nativeLinkConnect(link, java.util.Arrays.copyOf(callId, 16), pub, sec, token, unhex(a[3]), unhex(a[2]), psk,
        new int[] {4}, new int[] {step == NativeCalls.STEP_DIAL ? NativeCalls.KIND_FORWARD : NativeCalls.KIND_STUN}, new String[] {host},
        new int[] {housePort}, step, 250);
    check(r == 0, "connect " + r);
    long t0 = System.currentTimeMillis();
    int s = NativeCalls.LINK_IDLE;
    while (s != NativeCalls.LINK_CONNECTED && s != NativeCalls.LINK_FAILED && s != NativeCalls.LINK_CLOSED) s = NativeCalls.nativeLinkWait(link, s, 30000);
    long[] info = new long[NativeCalls.INFO_SIZE];
    String pair = NativeCalls.nativeLinkInfo(link, info);
    if (s != NativeCalls.LINK_CONNECTED) {
      System.out.println("{\"connected\":false,\"reason\":" + info[NativeCalls.INFO_REASON] + ",\"reason_text\":\"" + NativeCalls.nativeReasonText((int) info[NativeCalls.INFO_REASON]) + "\"}");
      NativeCalls.nativeLinkFree(link);
      return;
    }
    String resultStep = NativeCalls.nativeLinkResultStep(link);
    long ms = System.currentTimeMillis() - t0;
    int frames = (int) (Double.parseDouble(a[8]) * 50), seq = 0, audio = 0, bad = 0, reports = 0;
    byte[] msg = new byte[1024], buf = new byte[1024];
    long start = System.currentTimeMillis();
    for (int f = 0; f < frames; f++) {
      long wait = start + f * 20L - System.currentTimeMillis();
      if (wait > 0) Thread.sleep(wait);
      for (int i = 0; i < 320; i++) { short v = (short) (6000 * Math.sin(2 * Math.PI * 440 * (f * 320 + i) / 16000.0)); pcm[2 * i] = (byte) v; pcm[2 * i + 1] = (byte) (v >> 8); }
      int n = NativeCalls.nativeOpusEncode(codec, pcm, pkt);
      if (n > 0) {
        int ts = f * 320;
        msg[0] = 1; msg[1] = 1;
        msg[2] = (byte) (seq >>> 24); msg[3] = (byte) (seq >>> 16); msg[4] = (byte) (seq >>> 8); msg[5] = (byte) seq;
        msg[6] = (byte) (ts >>> 24); msg[7] = (byte) (ts >>> 16); msg[8] = (byte) (ts >>> 8); msg[9] = (byte) ts;
        System.arraycopy(pkt, 0, msg, 10, n);
        check(NativeCalls.nativeLinkSend(link, msg, 0, 10 + n) == 0, "send");
        seq++;
      }
      int m;
      while ((m = NativeCalls.nativeLinkRecv(link, buf, 0)) > 0) {
        if (m < 10 || buf[0] != 1) { bad++; continue; }
        if (buf[1] == 3) reports++;
        if (buf[1] != 1) continue;
        audio++;
        byte[] op = java.util.Arrays.copyOfRange(buf, 10, m);
        if (NativeCalls.nativeOpusDecode(codec, op, op.length, out) != 0) bad++;
      }
    }
    NativeCalls.nativeLinkInfo(link, info);
    System.out.println("{\"connected\":true,\"ms\":" + ms + ",\"pq\":" + info[NativeCalls.INFO_PQ] + ",\"pair\":\"" + pair + "\",\"result_step\":\"" + resultStep
        + "\",\"audio\":" + audio + ",\"bad\":" + bad + ",\"reports\":" + reports + ",\"sent\":" + seq + ",\"messages_in\":" + info[NativeCalls.INFO_MESSAGES_IN] + "}");
    NativeCalls.nativeLinkClose(link);
    NativeCalls.nativeLinkFree(link);
    NativeCalls.nativeOpusFree(codec);
  }
}
