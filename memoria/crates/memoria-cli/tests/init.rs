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

#[test]
fn init_auto_approve_matches_listed_mcp_tools() {
    use std::io::Write;
    use std::process::Stdio;

    let project = tempfile::tempdir().unwrap();
    let output = memoria(project.path())
        .args([
            "init",
            "--tool",
            "cursor",
            "--api-url",
            "http://127.0.0.1:9",
            "--token",
            "test-token",
        ])
        .output()
        .unwrap();
    assert!(output.status.success(), "{output:?}");
    let config: serde_json::Value =
        serde_json::from_slice(&std::fs::read(project.path().join(".cursor/mcp.json")).unwrap())
            .unwrap();
    let mut approved: Vec<String> = config["mcpServers"]["memoria"]["autoApprove"]
        .as_array()
        .expect("autoApprove must be an array")
        .iter()
        .map(|v| v.as_str().unwrap().to_string())
        .collect();

    // Ask the remote MCP server which tools it actually lists.
    let mut mcp = memoria(project.path())
        .args([
            "mcp",
            "--api-url",
            "http://127.0.0.1:9",
            "--token",
            "test-token",
        ])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    mcp.stdin
        .take()
        .unwrap()
        .write_all(
            b"{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"tools/list\"}\n",
        )
        .unwrap();
    let listed = mcp.wait_with_output().unwrap();
    let mut tools: Vec<String> = String::from_utf8(listed.stdout)
        .unwrap()
        .lines()
        .filter_map(|line| serde_json::from_str::<serde_json::Value>(line).ok())
        .find(|v| v["id"] == 1)
        .expect("tools/list response")["result"]["tools"]
        .as_array()
        .unwrap()
        .iter()
        .map(|t| t["name"].as_str().unwrap().to_string())
        .collect();

    approved.sort();
    tools.sort();
    assert_eq!(approved, tools);
}

#[test]
fn init_and_rules_help_list_codex() {
    let project = tempfile::tempdir().unwrap();
    for command in ["init", "rules"] {
        let output = memoria(project.path())
            .args([command, "--help"])
            .output()
            .unwrap();
        let help = String::from_utf8(output.stdout).unwrap();
        assert!(
            help.contains("--tool <kiro|cursor|claude|codex|gemini>"),
            "{command} --help:
{help}"
        );
    }
}
