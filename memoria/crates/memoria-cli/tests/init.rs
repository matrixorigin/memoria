#![cfg(not(feature = "local-embedding"))]

use std::process::Command;

fn memoria(project: &std::path::Path) -> Command {
    let mut command = Command::new(env!("CARGO_BIN_EXE_memoria"));
    command.current_dir(project).env("HOME", project);
    command
}

#[test]
fn init_embedding_hint_can_be_rerun_for_all_selected_tools() {
    let project = tempfile::tempdir().unwrap();
    let first = memoria(project.path())
        .args(["init", "--tool", "kiro", "--tool", "cursor"])
        .output()
        .unwrap();
    assert!(first.status.success(), "{first:?}");
    let stdout = String::from_utf8(first.stdout).unwrap();
    let args = stdout
        .lines()
        .find_map(|line| line.trim().strip_prefix("or re-run with: memoria "))
        .expect("missing embedding setup command");

    let rerun = memoria(project.path())
        .args(args.split_whitespace())
        .output()
        .unwrap();
    assert!(rerun.status.success(), "{rerun:?}");
    for path in [".kiro/settings/mcp.json", ".cursor/mcp.json"] {
        let config: serde_json::Value =
            serde_json::from_slice(&std::fs::read(project.path().join(path)).unwrap()).unwrap();
        assert_eq!(
            config["mcpServers"]["memoria"]["env"]["EMBEDDING_PROVIDER"], "openai",
            "{path}"
        );
    }
}

#[test]
fn init_recommends_editing_in_place_when_rerunning_would_change_config() {
    for (dir, tool, options) in [
        ("other project", "cursor", &[][..]),
        (".", "codex", &[]),
        (".", "cursor", &["--embedding-model", "custom model"]),
        (".", "cursor", &["--embedding-dim", "384"]),
        (
            ".",
            "cursor",
            &["--embedding-base-url", "http://127.0.0.1:9"],
        ),
        (".", "cursor", &["--embedding-api-key", "placeholder"]),
        (".", "cursor", &["--db-url", "mysql://127.0.0.1:6001/test"]),
        (".", "cursor", &["--user", "example"]),
    ] {
        let project = tempfile::tempdir().unwrap();
        let output = memoria(project.path())
            .args(["--dir", dir, "init", "--tool", "kiro", "--tool", tool])
            .args(options)
            .output()
            .unwrap();
        assert!(output.status.success(), "{output:?}");
        let stdout = String::from_utf8(output.stdout).unwrap();
        assert!(!stdout.contains("memoria init "), "{stdout}");
        assert!(!stdout.contains("placeholder"), "{stdout}");
        assert!(stdout.contains("EMBEDDING_PROVIDER"), "{stdout}");
        assert!(stdout.contains("EMBEDDING_API_KEY"), "{stdout}");
    }
}
