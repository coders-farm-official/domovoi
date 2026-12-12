/*
 * Unit tests of libdomovoi_calls that need no house: the STUN lookup's
 * lifetime when the link closes during the name lookup (R8-CALLSNATIVE-1). Built and run by tests/unit.sh, also under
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

/* Many closes at every moment of a lookup, for the sanitizers. */
static void test_close_race(void) {
  for (int i = 0; i < 30; i++) {
    g_delay_ms = (i % 3) * 20;
    dc_link *l = new_link();
    stun_job j = {l, "public.test", 150 + (i % 4) * 100, 99, 0, {0}};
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

int main(void) {
  setvbuf(stdout, NULL, _IONBF, 0);
  test_close_during_lookup(100, 700, false, "close, then the lookup returns");
  test_close_during_lookup(100, 0, true, "close and free before the lookup returns");
  test_close_race();
  printf("%d checks, %d failed\n", checks, failures);
  return failures ? 1 : 0;
}
