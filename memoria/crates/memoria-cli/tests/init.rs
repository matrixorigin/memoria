#[cfg(not(feature = "local-embedding"))]
#[test]
fn init_embedding_hint_can_be_rerun_for_all_selected_tools() {
    use std::process::Command;

    let project = tempfile::tempdir().unwrap();
    let first = Command::new(env!("CARGO_BIN_EXE_memoria"))
        .current_dir(project.path())
        .args(["init", "--tool", "kiro", "--tool", "cursor"])
        .output()
        .unwrap();
    assert!(first.status.success(), "{first:?}");
    let stdout = String::from_utf8(first.stdout).unwrap();
    let args = stdout
        .lines()
        .find_map(|line| line.trim().strip_prefix("or re-run with: memoria "))
        .expect("missing embedding setup command");

    let rerun = Command::new(env!("CARGO_BIN_EXE_memoria"))
        .current_dir(project.path())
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
