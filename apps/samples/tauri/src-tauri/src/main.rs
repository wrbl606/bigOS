// SPDX-License-Identifier: GPL-3.0-or-later
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

fn main() {
    // bigOS already confines this app with bubblewrap and seccomp, and its
    // seccomp filter blocks user namespaces, so WebKitGTK's nested WebProcess
    // bubblewrap sandbox cannot start. Disable only that inner sandbox when
    // running inside bigOS; standalone development runs keep it enabled.
    if std::env::var_os("BIGOS_SANDBOX").is_some() {
        std::env::set_var("WEBKIT_DISABLE_SANDBOX_THIS_IS_DANGEROUS", "1");
    }

    tauri::Builder::default()
        .run(tauri::generate_context!())
        .expect("error while running bigOS Tauri sample");
}
