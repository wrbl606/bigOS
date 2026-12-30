/*
 * pam_zrnpasscode: PAM authentication against bigOS's zrn-passcoded vault.
 *
 * Denial's lock screen asks PAM; bigOS's shell account has no Unix password.
 * This module asks the conversation for the passcode and verifies it with the
 * root-owned zrn-passcoded daemon over its SOCK_SEQPACKET socket. The daemon
 * also checks the peer executable (configured allowlist, e.g. deniald), so
 * only the trusted shell can use this path.
 */
#define _GNU_SOURCE
#include <security/pam_appl.h>
#include <security/pam_modules.h>

#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "passcode-proto.h"

PAM_EXTERN int pam_sm_authenticate(pam_handle_t *pamh, int flags, int argc,
                                   const char **argv) {
	(void)flags;
	(void)argc;
	(void)argv;
	struct pam_conv *conv = NULL;
	if (pam_get_item(pamh, PAM_CONV, (const void **)&conv) != PAM_SUCCESS ||
	    conv == NULL || conv->conv == NULL) {
		return PAM_AUTHINFO_UNAVAIL;
	}

	struct pam_message msg = {
		.msg_style = PAM_PROMPT_ECHO_OFF,
		.msg = "Passcode: ",
	};
	const struct pam_message *msgp = &msg;
	struct pam_response *resp = NULL;
	if (conv->conv(1, &msgp, &resp, conv->appdata_ptr) != PAM_SUCCESS ||
	    resp == NULL || resp->resp == NULL) {
		if (resp != NULL) {
			free(resp);
		}
		return PAM_AUTH_ERR;
	}

	char pass[80];
	snprintf(pass, sizeof(pass), "%s", resp->resp);
	explicit_bzero(resp->resp, strlen(resp->resp));
	free(resp->resp);
	free(resp);

	char req[PC_MAX];
	char reply[PC_MAX];
	const char *pairs[] = { "pass", pass };
	int len = pc_build(req, sizeof(req), "verify", pairs, 1);
	int ok = 0;
	if (len > 0) {
		int r = pc_request(req, (size_t)len, reply, sizeof(reply),
		                   PC_TIMEOUT_CHECK_MS);
		ok = r > 0 && pc_ok(reply);
	}
	explicit_bzero(pass, sizeof(pass));
	explicit_bzero(req, sizeof(req));
	explicit_bzero(reply, sizeof(reply));
	return ok ? PAM_SUCCESS : PAM_AUTH_ERR;
}

PAM_EXTERN int pam_sm_setcred(pam_handle_t *pamh, int flags, int argc,
                              const char **argv) {
	(void)pamh;
	(void)flags;
	(void)argc;
	(void)argv;
	return PAM_SUCCESS;
}

PAM_EXTERN int pam_sm_acct_mgmt(pam_handle_t *pamh, int flags, int argc,
                                const char **argv) {
	(void)pamh;
	(void)flags;
	(void)argc;
	(void)argv;
	return PAM_SUCCESS;
}
