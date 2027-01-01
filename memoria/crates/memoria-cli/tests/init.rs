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
fn rules_writes_expected_files_keeps_existing_and_force_overwrites() {
    let cases: &[(&str, &[&str])] = &[
        (
            "kiro",
            &[
                ".kiro/steering/memory.md",
                ".kiro/steering/session-lifecycle.md",
                ".kiro/steering/memory-hygiene.md",
                ".kiro/steering/memory-branching-patterns.md",
                ".kiro/steering/goal-driven-evolution.md",
            ],
        ),
        (
            "cursor",
            &[
                ".cursor/rules/memory.mdc",
                ".cursor/rules/session-lifecycle.mdc",
                ".cursor/rules/memory-hygiene.mdc",
                ".cursor/rules/memory-branching-patterns.mdc",
                ".cursor/rules/goal-driven-evolution.mdc",
            ],
        ),
        (
            "claude",
            &[
                ".claude/rules/memory.md",
                ".claude/rules/session-lifecycle.md",
                ".claude/rules/memory-hygiene.md",
                ".claude/rules/memory-branching-patterns.md",
                ".claude/rules/goal-driven-evolution.md",
            ],
        ),
        ("codex", &["AGENTS.md"]),
        (
            "gemini",
            &[
                "GEMINI.md",
                ".gemini/session-lifecycle.md",
                ".gemini/memory-hygiene.md",
                ".gemini/memory-branching-patterns.md",
                ".gemini/goal-driven-evolution.md",
            ],
        ),
    ];
    for (tool, files) in cases {
        let project = tempfile::tempdir().unwrap();
        let out = memoria(project.path())
            .args(["rules", "--tool", tool])
            .output()
            .unwrap();
        assert!(out.status.success(), "{tool}: {out:?}");
        for file in *files {
            let path = project.path().join(file);
            assert!(path.is_file(), "{tool}: {file} should be written");
            assert!(
                std::fs::metadata(&path).unwrap().len() > 0,
                "{tool}: {file} empty"
            );
            std::fs::write(&path, "user edited").unwrap();
        }

        let out = memoria(project.path())
            .args(["rules", "--tool", tool])
            .output()
            .unwrap();
        assert!(out.status.success(), "{tool}: {out:?}");
        for file in *files {
            let content = std::fs::read_to_string(project.path().join(file)).unwrap();
            assert_eq!(
                content, "user edited",
                "{tool}: {file} overwritten without --force"
            );
        }

        let out = memoria(project.path())
            .args(["rules", "--tool", tool, "--force"])
            .output()
            .unwrap();
        assert!(out.status.success(), "{tool}: {out:?}");
        for file in *files {
            let content = std::fs::read_to_string(project.path().join(file)).unwrap();
            assert_ne!(
                content, "user edited",
                "{tool}: {file} not overwritten by --force"
            );
        }
    }
}
