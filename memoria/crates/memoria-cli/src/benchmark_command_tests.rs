//! Command-level benchmark status and report contracts using an offline executor.
use super::{benchmark, cmd_benchmark_with_executor};
use serde_json::{json, Value};

fn run(failure: Option<&str>, low_score: bool) -> (anyhow::Result<()>, Value, usize) {
    let dir = tempfile::tempdir().unwrap();
    let dataset = dir.path().join("dataset.json");
    let out = dir.path().join("report.json");
    let mut scenarios: Vec<_> = ["first", "second"]
        .into_iter()
        .map(|id| {
            json!({
                "scenario_id": id, "title": id, "difficulty": "L1", "horizon": "short",
                "tags": [], "seed_memories": [{"content": "expected"}],
                "steps": [{"action": "retrieve", "query": "q"}],
                "assertions": [{"query": "q", "expected_contents": ["expected"]}]
            })
        })
        .collect();
    if failure == Some("mixed") {
        scenarios[0]["assertions"] = json!([
            {"query": "before", "expected_contents": ["expected"]},
            {"query": "failed", "expected_contents": ["missing"]},
            {"query": "empty", "expected_contents": ["absent"]},
            {"query": "after", "expected_contents": ["expected"]}
        ]);
    }
    std::fs::write(
        &dataset,
        json!({"dataset_id": "fixture", "version": "1", "scenarios": scenarios}).to_string(),
    )
    .unwrap();

    let mut calls = 0;
    let result = cmd_benchmark_with_executor(
        dataset.to_str().unwrap(),
        Some(out.to_str().unwrap()),
        false,
        |scenario| {
            calls += 1;
            let first = scenario.scenario_id == "first";
            let setup_failed = first && failure == Some("setup");
            let step_failed = first && failure == Some("step");
            let assertion_failed = first && failure == Some("assertion");
            benchmark::ScenarioExecution {
                _scenario_id: scenario.scenario_id.clone(),
                error: setup_failed.then(|| "seed failed".into()),
                step_results: if setup_failed {
                    vec![]
                } else {
                    vec![benchmark::StepResult {
                        action: "retrieve".into(),
                        success: !step_failed,
                        error: step_failed.then(|| "step failed".into()),
                    }]
                },
                assertion_results: if setup_failed {
                    vec![]
                } else {
                    scenario
                        .assertions
                        .iter()
                        .map(|a| {
                            let failed = assertion_failed || a.query == "failed";
                            benchmark::AssertionResult {
                                query: a.query.clone(),
                                returned_contents: if low_score || failed || a.query == "empty" {
                                    vec![]
                                } else {
                                    vec!["expected".into()]
                                },
                                error: failed.then(|| "retrieval failed".into()),
                            }
                        })
                        .collect()
                },
            }
        },
    );
    let report = serde_json::from_str(&std::fs::read_to_string(out).unwrap()).unwrap();
    (result, report, calls)
}

fn assert_failed_run(failure: &str) -> Value {
    let (result, report, calls) = run(Some(failure), false);
    assert_eq!(calls, 2, "one failure must not skip the later scenario");
    assert_eq!(report["scenario_count"], 2);
    assert_eq!(report["results"][1]["scenario_id"], "second");
    assert_eq!(report["results"][1]["total_score"], 100.0);
    let error = result.expect_err("execution failure must propagate to the command status");
    assert!(error.to_string().contains("1 scenario"), "{error}");
    report
}

#[test]
fn setup_failure_returns_error_after_saving_report() {
    let report = assert_failed_run("setup");
    assert_eq!(report["results"][0]["total_score"], 0.0);
    assert_eq!(report["overall_score"], 50.0);
}

#[test]
fn step_failure_returns_error_after_saving_report() {
    assert_failed_run("step");
}

#[test]
fn retrieval_failure_returns_error_after_saving_report() {
    let report = assert_failed_run("assertion");
    assert_eq!(report["results"][0]["mqs_noise_rejection"], 0.0);
}

#[test]
fn saved_report_keeps_partial_credit_for_mixed_retrievals() {
    let report = assert_failed_run("mixed");
    let row = &report["results"][0];
    assert_eq!(row["aus_assertion_pass"], 50.0);
    assert_eq!(row["mqs_precision"], 50.0);
    assert_eq!(row["mqs_recall"], 50.0);
    // Both hits and the successful empty answer get noise credit.
    assert_eq!(row["mqs_noise_rejection"], 75.0);
    assert_eq!(row["total_score"], 64.17);
}

#[test]
fn successful_but_low_quality_measurement_is_not_an_execution_failure() {
    let (result, report, calls) = run(None, true);
    assert!(result.is_ok());
    assert_eq!(calls, 2);
    assert_eq!(report["results"][0]["mqs_noise_rejection"], 100.0);
    assert!(report["overall_score"].as_f64().unwrap() < 80.0);
}

#[test]
fn successful_high_quality_measurement_keeps_success() {
    let (result, report, calls) = run(None, false);
    assert!(result.is_ok());
    assert_eq!(calls, 2);
    assert_eq!(report["overall_score"], 100.0);
}
