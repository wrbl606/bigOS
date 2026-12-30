#include <stdio.h>
#include <stdint.h>
#include <stdbool.h>
#include <time.h>

enum { UNKNOWN, STARTING, OK, FAILED, HELD, ABSENT };
enum { IDLE, LOADING };
enum { START, LOAD_OK, LOAD_REFUSE, CRASH, STOP_SETTLE, LOOK, UNLOAD, RETRY };

typedef struct { uint64_t mark; bool loaded; int status; int phase; bool retried; } State;

static bool step(State s, int a, State *out) {
    switch (a) {
    case START:
        if (s.phase != IDLE) return false;
        if (s.loaded) { *out = (State){0, true, OK, IDLE, false}; return true; }
        if (s.mark >= 2) { *out = (State){s.mark, s.loaded, HELD, IDLE, false}; return true; }
        *out = (State){s.mark + 1, s.loaded, STARTING, LOADING, false}; return true;
    case LOAD_OK:
        if (s.phase != LOADING) return false;
        *out = (State){0, true, OK, IDLE, false}; return true;
    case LOAD_REFUSE:
        if (s.phase != LOADING) return false;
        *out = (State){0, false, FAILED, IDLE, false}; return true;
    case CRASH:
        *out = (State){s.mark, false, UNKNOWN, IDLE, false}; return true;
    case STOP_SETTLE:
        if (s.phase != LOADING) return false;
        *out = (State){0, s.loaded, UNKNOWN, IDLE, false}; return true;
    case LOOK:
        if (s.phase != IDLE) return false;
        if (s.status == HELD) { *out = s; return true; }
        if (s.loaded) { *out = (State){s.mark, true, OK, IDLE, false}; return true; }
        { int st = (s.status == OK) ? ABSENT : s.status;
          *out = (State){s.mark, false, st, IDLE, s.retried}; return true; }
    case UNLOAD:
        if (!s.loaded || s.phase != IDLE) return false;
        *out = (State){s.mark, false, s.status, IDLE, s.retried}; return true;
    case RETRY:
        if (s.phase != IDLE || s.status != HELD) return false;
        *out = (State){0, s.loaded, HELD, IDLE, true}; return true;
    }
    return false;
}

static uint64_t now_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000ull + (uint64_t)ts.tv_nsec;
}

int main(void) {
    State s = {0, false, UNKNOWN, IDLE, false};
    uint64_t sum = 0;
    uint64_t n = 50000000ull;
    uint64_t t0 = now_ns();
    for (uint64_t i = 0; i < n; i++) {
        State next;
        int act = (int)(i % 8);
        if (step(s, act, &next)) s = next;
        sum += s.mark + (s.loaded ? 1u : 0u) + (s.phase == LOADING ? 2u : 0u);
    }
    uint64_t t1 = now_ns();
    printf("model c ns=%llu sum=%llu\n", (unsigned long long)(t1 - t0), (unsigned long long)sum);
    return 0;
}
