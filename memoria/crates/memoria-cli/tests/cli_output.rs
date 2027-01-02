use std::process::{Command, Output};

const VERSION_LINE: &str = concat!("memoria ", env!("CARGO_PKG_VERSION"), "\n");

fn memoria(args: &[&str]) -> Output {
    Command::new(env!("CARGO_BIN_EXE_memoria"))
        .args(args)
        .output()
        .unwrap()
}

#[test]
fn version_is_printed_once_to_stdout() {
    let output = memoria(&["--version"]);
    assert!(output.status.success(), "{output:?}");
    assert!(output.stderr.is_empty(), "{output:?}");
    assert_eq!(String::from_utf8(output.stdout).unwrap(), VERSION_LINE);
}

#[test]
fn subcommand_help_only_uses_stdout() {
    let output = memoria(&["init", "--help"]);
    assert!(output.status.success(), "{output:?}");
    assert!(output.stderr.is_empty(), "{output:?}");
    assert!(String::from_utf8(output.stdout)
        .unwrap()
        .contains("Usage: memoria init"));
}

#[test]
fn invalid_options_keep_the_version_on_stderr() {
    let output = memoria(&["--unknown-option"]);
    assert_eq!(output.status.code(), Some(2), "{output:?}");
    assert!(output.stdout.is_empty());
    let stderr = String::from_utf8(output.stderr).unwrap();
    assert!(stderr.starts_with(VERSION_LINE), "{stderr}");
    assert!(stderr.contains("--unknown-option"), "{stderr}");
}
