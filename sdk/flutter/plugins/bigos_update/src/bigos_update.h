#ifndef BIGOS_UPDATE_H_
#define BIGOS_UPDATE_H_

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#if defined(_WIN32)
#define BIGOS_UPDATE_EXPORT __declspec(dllexport)
#else
#define BIGOS_UPDATE_EXPORT __attribute__((visibility("default")))
#endif

/* ABI version of the C shim; Dart checks this before using the library. */
BIGOS_UPDATE_EXPORT int bigos_update_abi_version(void);

/* Send one newline-framed JSON request to the daemon and return a newly
 * allocated JSON response string (or a JSON {"ok":false,"error":...} string
 * on transport failure). The caller owns the result and frees it with
 * bigos_update_string_free(). Returns NULL only on allocation failure.
 * socket_path may be NULL/empty for /run/bigos-updates/updates.sock. */
BIGOS_UPDATE_EXPORT char *bigos_update_request(const char *socket_path,
                                               const char *request_json,
                                               int timeout_ms);

BIGOS_UPDATE_EXPORT void bigos_update_string_free(char *value);

#ifdef __cplusplus
}
#endif

#endif /* BIGOS_UPDATE_H_ */
