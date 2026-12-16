/*
 * Unit tests of libdomovoi_calls that need no house: the STUN lookup's
 * lifetime and deadline (R8-CALLSNATIVE-1, -2), the public-address rule for
 * STUN servers (R8-IOS-CALLS-1) and nativeLinkSend's range check
 * (R8-CALLSNATIVE-5). Built and run by tests/unit.sh, also under
 * -fsanitize=address,undefined and -fsanitize=thread.
 *
 * The name lookups are made slow and deterministic by a getaddrinfo of this
 * program's own (the library is built to call it, tests/unit.sh):
 * "public.test" is 8.8.8.8, "private.test" 10.1.2.3, "cgnat.test" 100.64.1.1,
 * after g_delay_ms. Nothing is ever sent to the network: every test closes
 * the link or times out before the answer, or the server is refused.
 */
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <netdb.h>
#include <netinet/in.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

#include "../src/dc_internal.h"
#include "domovoi_calls.h"

static int failures, checks;
#define CHECK(cond, ...) \
  do { \
    checks++; \
    if (!(cond)) { \
      failures++; \
      printf("FAIL %s:%d: ", __FILE__, __LINE__); \
      printf(__VA_ARGS__); \
      printf("\n"); \
    } else { \
      printf("ok: "); \
      printf(__VA_ARGS__); \
      printf("\n"); \
    } \
  } while (0)

static volatile int g_delay_ms;

static const char *mapped_name(const char *node) {
  if (!node) return node;
  if (!strcmp(node, "public.test")) return "8.8.8.8";
  if (!strcmp(node, "private.test")) return "10.1.2.3";
  if (!strcmp(node, "cgnat.test")) return "100.64.1.1";
  if (!strcmp(node, "linklocal.test")) return "169.254.1.1";
  return node;
}

/* libuv's resolver thread calls this in place of getaddrinfo (tests/unit.sh
 * builds the library with -Dgetaddrinfo=dc_test_getaddrinfo). */
int dc_test_getaddrinfo(const char *node, const char *service, const struct addrinfo *hints, struct addrinfo **res) {
  if (g_delay_ms > 0) {
    struct timespec ts = {g_delay_ms / 1000, (long) (g_delay_ms % 1000) * 1000000L};
    nanosleep(&ts, NULL);
  }
  return getaddrinfo(mapped_name(node), service, hints, res);
}

static double now_ms(void) {
  struct timespec ts;
  clock_gettime(CLOCK_MONOTONIC, &ts);
  return (double) ts.tv_sec * 1e3 + (double) ts.tv_nsec / 1e6;
}
static void sleep_ms(int ms) {
  struct timespec ts = {ms / 1000, (long) (ms % 1000) * 1000000L};
  nanosleep(&ts, NULL);
}

/* ── the public-address rule ─────────────────────────────────────────── */

static bool pub4(const char *t) {
  struct sockaddr_in a;
  memset(&a, 0, sizeof(a));
  a.sin_family = AF_INET;
  if (inet_pton(AF_INET, t, &a.sin_addr) != 1) {
    printf("bad test address %s\n", t);
    exit(2);
  }
  return dc_stun_address_public((struct sockaddr *) &a);
}
static bool pub6(const char *t) {
  struct sockaddr_in6 a;
  memset(&a, 0, sizeof(a));
  a.sin6_family = AF_INET6;
  if (inet_pton(AF_INET6, t, &a.sin6_addr) != 1) {
    printf("bad test address %s\n", t);
    exit(2);
  }
  return dc_stun_address_public((struct sockaddr *) &a);
}

static void test_public_rule(void) {
  const char *no4[] = {"0.0.0.0", "10.0.0.1", "10.255.255.255", "127.0.0.1", "127.1.2.3", "100.64.0.1", "100.127.255.254",
                       "169.254.169.254", "172.16.0.1", "172.31.255.255", "192.0.0.1", "192.0.2.1", "192.88.99.1",
                       "192.168.1.20", "198.18.0.1", "198.19.255.255", "198.51.100.7", "203.0.113.9", "224.0.0.1",
                       "239.255.255.250", "240.0.0.1", "255.255.255.255"};
  for (size_t i = 0; i < sizeof(no4) / sizeof(no4[0]); i++) CHECK(!pub4(no4[i]), "IPv4 %s refused", no4[i]);
  const char *yes4[] = {"8.8.8.8", "1.1.1.1", "100.63.255.255", "100.128.0.1", "172.15.255.255", "172.32.0.1",
                        "192.0.3.1", "192.167.255.255", "198.17.255.255", "198.20.0.1", "203.0.114.1", "223.255.255.255",
                        "11.0.0.1", "126.255.255.255", "128.0.0.1", "169.253.1.1", "169.255.1.1"};
  for (size_t i = 0; i < sizeof(yes4) / sizeof(yes4[0]); i++) CHECK(pub4(yes4[i]), "IPv4 %s accepted", yes4[i]);
  const char *no6[] = {"::", "::1", "::ffff:10.0.0.1", "::ffff:8.8.8.8", "64:ff9b::808:808", "fc00::1", "fd12:3456::1",
                       "fe80::1", "febf::1", "ff02::1", "2001::1", "2001:1::1", "2001:db8::1", "2002:808:808::1",
                       "3fff::1", "3fff:fff::1", "100::1", "1::1", "4000::1", "fec0::1"};
  for (size_t i = 0; i < sizeof(no6) / sizeof(no6[0]); i++) CHECK(!pub6(no6[i]), "IPv6 %s refused", no6[i]);
  const char *yes6[] = {"2606:4700:4700::1111", "2001:4860:4860::8888", "2a00:1450:4001::1", "2001:200::1", "2400::1",
                        "3000::1", "3ffe::1", "2001:2::1"};
  /* 2001:2::/48 is benchmarking, 2001::/23 ends at 2001:1ff: 2001:2::1 is inside it (refused) */
  for (size_t i = 0; i < sizeof(yes6) / sizeof(yes6[0]); i++) {
    bool want = strcmp(yes6[i], "2001:2::1") != 0;
    CHECK(pub6(yes6[i]) == want, "IPv6 %s %s", yes6[i], want ? "accepted" : "refused");
  }
  struct sockaddr_storage other;
  memset(&other, 0, sizeof(other));
  other.ss_family = AF_UNIX;
  CHECK(!dc_stun_address_public((struct sockaddr *) &other), "another family refused");
  CHECK(!dc_stun_address_public(NULL), "NULL refused");
}

/* ── nativeLinkSend's range check ────────────────────────────────────── */

static void test_region(void) {
  CHECK(dc_region_ok(100, 0, 100), "whole array");
  CHECK(dc_region_ok(100, 99, 1), "last byte");
  CHECK(!dc_region_ok(100, 100, 1), "past the end");
  CHECK(!dc_region_ok(100, 0, 101), "too long");
  CHECK(!dc_region_ok(100, -1, 5), "negative offset");
  CHECK(!dc_region_ok(100, 0, 0), "empty");
  CHECK(!dc_region_ok(100, 0, -1), "negative length");
  CHECK(!dc_region_ok(100, 0x7fffffff, 1), "off = INT_MAX, len 1 (off + len wraps negative)");
  CHECK(!dc_region_ok(100, 0x7fffffff, 0x7fffffff), "off = len = INT_MAX");
  CHECK(!dc_region_ok(100, 0x7fffff00, 0x200), "off + len just past INT_MAX");
  CHECK(!dc_region_ok(100, 50, 0x7fffffff), "huge length");
  CHECK(!dc_region_ok(-1, 0, 1), "negative array length");
  CHECK(!dc_region_ok(0, 0, 1), "empty array");
}

/* ── the STUN lookup ─────────────────────────────────────────────────── */

typedef struct {
  dc_link *link;
  const char *host;
  int timeout_ms;
  int result;
  double ms;
  dc_address mapped;
} stun_job;

static void *stun_thread(void *arg) {
  stun_job *j = arg;
  double t0 = now_ms();
  j->result = dc_link_stun(j->link, j->host, 3478, j->timeout_ms, &j->mapped);
  j->ms = now_ms() - t0;
  return NULL;
}

static dc_link *new_link(void) {
  dc_link_config cfg;
  memset(&cfg, 0, sizeof(cfg));
  int err = 0;
  dc_link *l = dc_link_new(&cfg, &err);
  if (!l) {
    printf("dc_link_new failed: %d\n", err);
    exit(2);
  }
  return l;
}

/* The link closes while the name is being looked up (a hang-up during set-up):
 * the caller leaves with CLOSED, and the lookup's callback, when the resolver
 * returns, finds its request alive (ASan: no use after free). */
static void test_close_during_lookup(int close_after_ms, int wait_after_ms, bool free_at_once, const char *what) {
  g_delay_ms = 400;
  dc_link *l = new_link();
  stun_job j = {l, "public.test", 5000, 99, 0, {0}};
  pthread_t t;
  pthread_create(&t, NULL, stun_thread, &j);
  sleep_ms(close_after_ms);
  dc_link_close(l);
  pthread_join(t, NULL);
  CHECK(j.result == DC_ERR_CLOSED, "%s: dc_link_stun gives CLOSED (%d)", what, j.result);
  CHECK(j.ms < 350, "%s: and leaves at once, not when the lookup returns (%.0f ms)", what, j.ms);
  if (!free_at_once) sleep_ms(wait_after_ms); /* the lookup returns while the link is closed, not freed */
  dc_link_free(l);
  CHECK(true, "%s: the link is freed after the lookup returned", what);
}

/* The deadline covers the lookup: a slow name lookup is a TIMEOUT at the
 * deadline, not whenever the resolver gives up. */
static void test_deadline_covers_lookup(void) {
  g_delay_ms = 900;
  dc_link *l = new_link();
  stun_job j = {l, "public.test", 250, 99, 0, {0}};
  pthread_t t;
  pthread_create(&t, NULL, stun_thread, &j);
  pthread_join(t, NULL);
  CHECK(j.result == DC_ERR_TIMEOUT, "a slow name lookup times out (%d)", j.result);
  CHECK(j.ms >= 200 && j.ms < 600, "...at the deadline, lookup included (%.0f ms for a 250 ms deadline)", j.ms);
  sleep_ms(1000); /* the lookup returns after the deadline: ignored, nothing sent */
  dc_link_free(l);
  CHECK(true, "freed after the late lookup");
}

static void test_refused(const char *host, const char *what) {
  g_delay_ms = 0;
  dc_link *l = new_link();
  stun_job j = {l, host, 2000, 99, 0, {0}};
  stun_thread(&j);
  CHECK(j.result == DC_ERR_INVALID, "%s refused as a STUN server (%d, %.0f ms)", what, j.result, j.ms);
  CHECK(j.ms < 1000, "%s: refused at once, nothing waited for", what);
  dc_link_free(l);
}

/* Many closes at every moment of a lookup, for the sanitizers. */
static void test_close_race(void) {
  for (int i = 0; i < 30; i++) {
    g_delay_ms = (i % 3) * 20;
    dc_link *l = new_link();
    stun_job j = {l, (i % 2) ? "public.test" : "private.test", 150 + (i % 4) * 100, 99, 0, {0}};
    pthread_t t;
    pthread_create(&t, NULL, stun_thread, &j);
    sleep_ms((i * 7) % 50);
    if (i % 5 == 4) {
      dc_link_free(l); /* a close from this thread joins the loop thread; the caller has left or leaves */
      pthread_join(t, NULL);
    } else {
      dc_link_close(l);
      pthread_join(t, NULL);
      dc_link_free(l);
    }
  }
  CHECK(true, "30 closes at every moment of a lookup");
}

/* R8M-CALLSNATIVE-1: the link's idle timer (IDLE_MS, 300 ms in this build)
 * is refreshed by every ordered frame. It once used uv_timer_again on a
 * timer without a repeat, which does nothing, so every call ended at the idle
 * time. Here a link kept alive by frames outlives three idle times; one
 * without frames idles out with LOST. */
extern void dc_test_idle_op(dc_link *l, int op);

static int idle_reason(dc_link *l, int *state) {
  dc_link_info info;
  dc_link_info_get(l, &info);
  *state = info.state;
  return info.reason;
}

static void test_idle_timer(void) {
  int st;
  dc_link *quiet = new_link();
  dc_link *busy = new_link();
  dc_test_idle_op(quiet, 1);
  dc_test_idle_op(busy, 1);
  for (int i = 0; i < 20; i++) { /* 20 x 60 ms = 1200 ms = 4 idle times */
    sleep_ms(60);
    dc_test_idle_op(busy, 2);
  }
  idle_reason(busy, &st);
  CHECK(st == DC_LINK_CONNECTED, "a link with ordered frames flowing stays up past 4 idle times (state %d)", st);
  int r = idle_reason(quiet, &st);
  CHECK(st == DC_LINK_CLOSED && r == DC_REASON_LOST, "a link with no frames idles out as LOST (state %d, reason %d)", st,
        r);
  sleep_ms(500); /* frames stop: now it idles out too */
  r = idle_reason(busy, &st);
  CHECK(st == DC_LINK_CLOSED && r == DC_REASON_LOST, "...and once the frames stop, so does that one (state %d, reason %d)",
        st, r);
  dc_link_free(quiet);
  dc_link_free(busy);
}

int main(void) {
  setvbuf(stdout, NULL, _IONBF, 0);
  test_public_rule();
  test_region();
  test_refused("private.test", "a name that resolves to 10.1.2.3");
  test_refused("cgnat.test", "a name that resolves to 100.64.1.1");
  test_refused("linklocal.test", "a name that resolves to 169.254.1.1");
  test_refused("192.168.1.40", "the address 192.168.1.40");
  test_refused("127.0.0.1", "the address 127.0.0.1 (no loopback exception outside the tests)");
  test_deadline_covers_lookup();
  test_close_during_lookup(0, 700, false, "close at once, the lookup (a black hole for 400 ms) returns later");
  test_close_during_lookup(100, 700, false, "close, then the lookup returns");
  test_close_during_lookup(100, 0, true, "close and free before the lookup returns");
  test_close_race();
  test_idle_timer();
  printf("%d checks, %d failed\n", checks, failures);
  return failures ? 1 : 0;
}
