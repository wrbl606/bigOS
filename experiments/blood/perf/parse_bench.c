#include <stdio.h>
#include <stdint.h>
#include <string.h>
#include <time.h>
static const char *TEXT = "module|zrn_led|zrn-led|Notification light\nmodule|zrn_haptic|zrn-haptic|Vibration motor\nmodule|zrn_hotplug|zrn-hotplug|Core power\nunit|ztoscirrusaudio.service||ztOSCirrusAudio\nunit|ztoscsf-sensorhub.service||ztOSCoreSensorFramework: sensor hub\nunit|ztoscsf-sensord.service||ztOSCoreSensorFramework: sensors\nunit|ztoscorenetworking-modem.service||ztOSCoreNetworking: modem\nunit|ztoscorenetworking.service||ztOSCoreNetworking: calls, messages, data\nunit|zrnperfd.service||Performance\nsession|deniald||Denial\n";
static uint64_t now_ns(void) { struct timespec ts; clock_gettime(CLOCK_MONOTONIC, &ts); return (uint64_t)ts.tv_sec*1000000000ull + (uint64_t)ts.tv_nsec; }
static uint64_t parse_c(const char *text) {
    char kind[16], id[64], arg[64], title[48];
    uint64_t count = 0;
    const char *p = text;
    while (*p) {
        const char *end = p; while (*end && *end != '\n') end++;
        size_t len = (size_t)(end - p);
        if (len > 0 && len < 255 && p[0] != '#') {
            char line[256];
            memcpy(line, p, len); line[len] = 0;
            char *fields[4] = { kind, id, arg, title };
            size_t sizes[4] = { sizeof kind, sizeof id, sizeof arg, sizeof title };
            char *at = line;
            for (int i = 0; i < 4 && at; i++) {
                char *bar = i < 3 ? strchr(at, '|') : NULL;
                if (bar) *bar = 0;
                snprintf(fields[i], sizes[i], "%s", at);
                at = bar ? bar + 1 : NULL;
            }
            if (id[0] && (!strcmp(kind, "module") || !strcmp(kind, "unit") || !strcmp(kind, "session"))) count++;
        }
        p = *end ? end + 1 : end;
    }
    return count;
}
int main(void) {
    uint64_t sum = 0, n = 100000;
    uint64_t t0 = now_ns();
    for (uint64_t i = 0; i < n; i++) sum += parse_c(TEXT);
    uint64_t t1 = now_ns();
    printf("parse c ns=%llu sum=%llu\n", (unsigned long long)(t1 - t0), (unsigned long long)sum);
    return 0;
}
