//! free2z — the content surface of the three-app split (#904).
//!
//! This process renders third-party content: article embeds, remote images,
//! livestream SDKs, AI output. It therefore registers **no privileged plugin**
//! and **no command of its own**, so there is nothing for a hostile subframe to
//! reach even under the Wry frame-confusion defect (#367): every privileged
//! operation is a scoped, revocable, native-confirmed grant issued by the
//! wallet authority over the cross-surface bridge (#905), never a command in
//! this invoke handler.
//!
//! There is still no `invoke_handler` here, and #918 deliberately did not add
//! one. The ten `oauth_*` commands ZUULI carries were NOT ported: they hand an
//! OAuth authorization code and its PKCE verifier back to the renderer, which
//! is a sign-in credential, and #367 means the frame asking might not be ours.
//! The frontend's native OAuth transport was deleted instead — see
//! `../../src/lib/oauth/transport.ts`.
//!
//! What #918 did add is `tauri-plugin-http`. It registers `plugin:http|fetch`
//! rather than an app command, holds no local authority, and reaches only the
//! URL scope named in `../capabilities/*.json`.

use tauri::Manager as _;

pub mod purchase_bridge;
pub mod purchase_policy;

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    // Install before plugins or filesystem access: even startup/storage failures
    // must not fall back to a hook that formats an unredacted panic payload.
    let diagnostics = std::sync::Arc::new(f2z_diagnostics::Store::memory());
    let _ = f2z_diagnostics::install(std::sync::Arc::clone(&diagnostics));
    tauri::Builder::default()
        .plugin(purchase_bridge::restrict(tauri_plugin_opener::init(), cfg!(target_os = "android")))
        .plugin(tauri_plugin_deep_link::init())
        .plugin(purchase_bridge::restrict(tauri_plugin_http::init(), cfg!(target_os = "android")))
        .setup(move |app| {
            // Full/read-only storage loses persistence, never the bounded hook.
            if let Ok(directory) = app.path().app_data_dir() {
                let _ = std::fs::create_dir_all(&directory).and_then(|()| {
                    diagnostics.attach_file(&directory.join("native-diagnostics-v1.log"))
                });
            }
            Ok(())
        })
        .append_invoke_initialization_script(if cfg!(target_os = "android") {
            "Object.defineProperty(window, '__FREE2Z_ANDROID_PURCHASES_UNAVAILABLE__', { value: true, writable: false, configurable: false });"
        } else { "" })
        .run(tauri::generate_context!())
        .expect("error while running tauri application");
}

#[cfg(test)]
mod tests {
    /// The content surface must never gain a privileged plugin. A dependency is
    /// the only way one could arrive, and the manifest is the reviewable record
    /// of that, so this asserts against the manifest rather than a symbol.
    #[test]
    fn manifest_links_no_privileged_plugin() {
        let manifest = include_str!("../Cargo.toml");
        for forbidden in ["tauri-plugin-zcash", "tauri-plugin-f2zmsg"] {
            assert!(
                !manifest.contains(&format!("\n{forbidden} =")),
                "free2z must not link {forbidden}: it renders third-party content"
            );
        }
    }

    /// The native HTTP client must stay stateless. `cookies` is in the plugin's
    /// DEFAULT feature set, so re-enabling it is a one-word edit — and it would
    /// install a process-wide cookie jar that every request rides, turning a
    /// scoped network client into an ambient-authority one (#918).
    #[test]
    fn the_native_http_client_carries_no_cookie_jar() {
        let manifest = include_str!("../Cargo.toml");
        let entry = manifest
            .split("\ntauri-plugin-http = ")
            .nth(1)
            .and_then(|rest| rest.split("] }").next())
            .expect("the tauri-plugin-http dependency entry");
        assert!(
            entry.contains("default-features = false"),
            "tauri-plugin-http must opt out of its default features; `cookies` is one of them"
        );
        assert!(
            !entry.contains("\"cookies\""),
            "free2z's HTTP client must carry no cookie jar: it authenticates with a header"
        );
    }

    /// The whole security property of this surface is that there is no command
    /// to reach. `invoke_handler` is the only way one could appear, and it is
    /// one line, so the source is asserted rather than the doc comment.
    #[test]
    fn no_invoke_handler_is_registered() {
        let source = include_str!("lib.rs");
        let builder = source
            .split("pub fn run() {")
            .nth(1)
            .and_then(|rest| rest.split("\n}").next())
            .expect("the run() body");
        // The Android purchase notice is a constant fail-closed flag. It is the
        // only initialization script run() may install. A diagnostic broadcast,
        // a second script, or a command still fails this test.
        const NOTICE: &str = "Object.defineProperty(window, '__FREE2Z_ANDROID_PURCHASES_UNAVAILABLE__', { value: true, writable: false, configurable: false });";
        assert!(
            purchase_notice_is_the_only_remote_injection(builder, NOTICE),
            "no diagnostics broadcast into remote frames"
        );
        assert!(
            !builder.contains("invoke_handler"),
            "free2z must register no command: #367 means a remote subframe could call it"
        );
    }

    fn purchase_notice_is_the_only_remote_injection(builder: &str, notice: &str) -> bool {
        if builder.contains(".emit(")
            || builder.contains(".emit_to(")
            || builder.contains("invoke_handler")
        {
            return false;
        }
        if builder.matches(notice).count() != 1 || notice.contains("initialization_script") {
            return false;
        }
        let rest = builder.replacen(
            &format!(".append_invoke_initialization_script(if cfg!(target_os = \"android\") {{\n            \"{notice}\"\n        }} else {{ \"\" }})"),
            "",
            1,
        );
        !rest.contains("initialization_script") && !rest.contains(notice)
    }

    #[test]
    fn a_second_initialization_script_is_rejected() {
        let source = include_str!("lib.rs");
        let builder = source
            .split("pub fn run() {")
            .nth(1)
            .and_then(|rest| rest.split("\n}").next())
            .expect("the run() body");
        let extra = format!("{builder}\n.append_invoke_initialization_script(\"diagnostics\")");
        assert!(!purchase_notice_is_the_only_remote_injection(
            &extra,
            "Object.defineProperty(window, '__FREE2Z_ANDROID_PURCHASES_UNAVAILABLE__', { value: true, writable: false, configurable: false });",
        ));
    }
}
