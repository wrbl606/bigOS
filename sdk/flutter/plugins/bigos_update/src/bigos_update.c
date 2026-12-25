#include "bigos_update.h"

#include <errno.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <sys/un.h>
#include <unistd.h>

#define BIGOS_UPDATE_ABI 1
#define BIGOS_UPDATE_DEFAULT_SOCKET "/run/bigos-updates/updates.sock"
#define BIGOS_UPDATE_MAX_REQUEST (64 * 1024)
#define BIGOS_UPDATE_MAX_RESPONSE (1024 * 1024)
#define BIGOS_UPDATE_DEFAULT_TIMEOUT_MS 10000

static char *json_error(const char *message) {
    const unsigned char *s = (const unsigned char *)(message ? message : "unknown error");
    size_t n = strlen((const char *)s);
    char *out = (char *)malloc(n * 6 + 64);
    if (!out) return NULL;
    char *p = out;
    memcpy(p, "{\"ok\":false,\"error\":\"", 21);
    p += 21;
    for (size_t i = 0; i < n; i++) {
        unsigned char c = s[i];
        switch (c) {
        case '"': *p++ = '\\'; *p++ = '"'; break;
        case '\\': *p++ = '\\'; *p++ = '\\'; break;
        case '\n': *p++ = '\\'; *p++ = 'n'; break;
        case '\r': *p++ = '\\'; *p++ = 'r'; break;
        case '\t': *p++ = '\\'; *p++ = 't'; break;
        default:
            if (c < 0x20) {
                p += sprintf(p, "\\u%04x", (unsigned)c);
            } else {
                *p++ = (char)c;
            }
        }
    }
    memcpy(p, "\"}", 2);
    p += 2;
    *p = '\0';
    return out;
}

int bigos_update_abi_version(void) {
    return BIGOS_UPDATE_ABI;
}

void bigos_update_string_free(char *value) {
    free(value);
}

static char *request_error(const char *what, int err) {
    char buf[256];
    if (err) {
        snprintf(buf, sizeof(buf), "%s: %s", what, strerror(err));
    } else {
        snprintf(buf, sizeof(buf), "%s", what);
    }
    return json_error(buf);
}

char *bigos_update_request(const char *socket_path, const char *request_json,
                           int timeout_ms) {
    if (!request_json) return json_error("request is NULL");
    size_t request_len = strlen(request_json);
    if (request_len == 0) return json_error("request is empty");
    if (request_len > BIGOS_UPDATE_MAX_REQUEST)
        return json_error("request is too large");
    if (strchr(request_json, '\n') || strchr(request_json, '\r'))
        return json_error("request must be a single JSON line without newlines");
    if (!socket_path || !socket_path[0]) socket_path = BIGOS_UPDATE_DEFAULT_SOCKET;
    if (strlen(socket_path) >= sizeof(((struct sockaddr_un *)0)->sun_path))
        return json_error("socket path is too long");
    if (timeout_ms <= 0) timeout_ms = BIGOS_UPDATE_DEFAULT_TIMEOUT_MS;

    int fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (fd < 0) return request_error("socket", errno);

    struct timeval tv;
    tv.tv_sec = timeout_ms / 1000;
    tv.tv_usec = (timeout_ms % 1000) * 1000;
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
    setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));

    struct sockaddr_un addr;
    memset(&addr, 0, sizeof(addr));
    addr.sun_family = AF_UNIX;
    snprintf(addr.sun_path, sizeof(addr.sun_path), "%s", socket_path);
    if (connect(fd, (struct sockaddr *)&addr, sizeof(addr)) != 0) {
        int err = errno;
        close(fd);
        return request_error("connect", err);
    }

    char *payload = (char *)malloc(request_len + 2);
    if (!payload) {
        close(fd);
        return NULL;
    }
    memcpy(payload, request_json, request_len);
    payload[request_len] = '\n';
    payload[request_len + 1] = '\0';
    size_t sent = 0;
    size_t total = request_len + 1;
    while (sent < total) {
        ssize_t n = send(fd, payload + sent, total - sent, MSG_NOSIGNAL);
        if (n < 0) {
            if (errno == EINTR) continue;
            int err = errno;
            free(payload);
            close(fd);
            return request_error("send", err);
        }
        if (n == 0) {
            free(payload);
            close(fd);
            return request_error("send returned zero bytes", 0);
        }
        sent += (size_t)n;
    }
    free(payload);

    char *response = (char *)malloc(BIGOS_UPDATE_MAX_RESPONSE + 1);
    if (!response) {
        close(fd);
        return NULL;
    }
    size_t used = 0;
    int saw_newline = 0;
    for (;;) {
        if (used >= BIGOS_UPDATE_MAX_RESPONSE) {
            free(response);
            close(fd);
            return json_error("daemon response is too large");
        }
        ssize_t n = recv(fd, response + used, BIGOS_UPDATE_MAX_RESPONSE - used, 0);
        if (n < 0) {
            if (errno == EINTR) continue;
            int err = errno;
            free(response);
            close(fd);
            return request_error("receive", err);
        }
        if (n == 0) break;
        size_t before = used;
        used += (size_t)n;
        if (memchr(response + before, '\n', (size_t)n)) {
            saw_newline = 1;
            break;
        }
    }
    close(fd);
    if (used == 0) {
        free(response);
        return json_error(saw_newline ? "empty daemon response" : "daemon closed the connection");
    }
    while (used > 0 && (response[used - 1] == '\n' || response[used - 1] == '\r'))
        used--;
    response[used] = '\0';
    char *trimmed = (char *)realloc(response, used + 1);
    return trimmed ? trimmed : response;
}
