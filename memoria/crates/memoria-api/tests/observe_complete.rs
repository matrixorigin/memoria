//! Exercise both extraction paths through the authenticated HTTP endpoint.
use serde_json::{json, Value};

mod support;

#[tokio::test]
async fn complete_observation_preserves_the_correction_or_rejects_before_storage() {
    let key = uuid::Uuid::new_v4().to_string();
    let tail = "Final correction: use Python.";
    let dialogue = format!("{}{}", "界".repeat(500), tail);
    let (model, _shutdown) = memoria_test_utils::spawn_fake_llm(vec![(
        "Final correction: use Python.",
        json!([{"type":"profile","content":"The user prefers Python."}]),
    )])
    .await;
    for (llm, expected) in [
        (Some(model), "The user prefers Python."),
        (None, dialogue.as_str()),
    ] {
        let server = support::multi_db::spawn_api_server(
            "observe_complete",
            4,
            key.clone(),
            None,
            llm,
            None,
            false,
        )
        .await;
        let owner = uuid::Uuid::new_v4().simple().to_string();
        let post = |text: &str| {
            server
                .client
                .post(format!("{}/v1/observe/complete", server.base))
                .header("Authorization", format!("Memoria-Owner {key}"))
                .header("X-User-Id", &owner)
                .json(&json!({"messages":[{"role":"user","content":text}]}))
                .send()
        };
        let malformed = json!({"messages":[{"role":"tool","content":"private tool result"}]});
        let invalid = server
            .client
            .post(format!("{}/v1/observe/complete", server.base))
            .header("Authorization", format!("Memoria-Owner {key}"))
            .header("X-User-Id", &owner)
            .json(&malformed)
            .send()
            .await
            .unwrap();
        assert_eq!(invalid.status().as_u16(), 422);
        let oversize = "界".repeat(2000);
        assert_eq!(post(&oversize).await.unwrap().status().as_u16(), 422);
        assert!(server
            .service()
            .list_active(&owner, 10)
            .await
            .unwrap()
            .is_empty());
        let response = post(&dialogue).await.unwrap();
        assert!(response.status().is_success(), "{}", response.status());
        let body: Value = response.json().await.unwrap();
        assert_eq!(body["memories"][0]["content"], expected);
        let stored = server.service().list_active(&owner, 10).await.unwrap();
        assert_eq!(stored.len(), 1);
        assert_eq!(stored[0].content, expected);
    }
}

#[tokio::test]
async fn isolated_user_claims_require_supported_extraction_and_never_fall_back_to_raw() {
    let key = uuid::Uuid::new_v4().to_string();
    const CLAIM: &str = "Actually I prefer Rust; use Rust for this project.";
    let long = format!("{}{}", "繁體校對字表".repeat(320), CLAIM);
    let (model, shutdown) = memoria_test_utils::spawn_fake_llm(vec![
        (CLAIM, json!([{"type":"profile","confidence":1.0}])),
        ("use that instead", json!([])),
        ("Yes, that is correct.", json!([])),
        ("positional decision", json!([["profile", 1.0]])),
        (
            "Do not save",
            json!([{"type":"profile","confidence":1.0,"content":"altered quote"}]),
        ),
        (
            "two decisions",
            json!([{"type":"profile","confidence":1.0},{"type":"semantic","confidence":0.8}]),
        ),
    ])
    .await;
    for configured in [true, false] {
        let server = support::multi_db::spawn_api_server(
            "standalone_user",
            4,
            key.clone(),
            None,
            configured.then(|| model.clone()),
            None,
            false,
        )
        .await;
        for (text, status, persist) in [
            ("Actually, use that instead.", 200, false),
            ("Yes, that is correct.", 200, false),
            ("positional decision", 503, false),
            ("Do not save the statement: I prefer Go.", 503, false),
            ("two decisions", 503, false),
            (CLAIM, 200, true),
            (long.as_str(), 200, true),
        ] {
            let owner = uuid::Uuid::new_v4().simple().to_string();
            let response = server
                .client
                .post(format!("{}/v1/observe/standalone", server.base))
                .header("Authorization", format!("Memoria-Owner {key}"))
                .header("X-User-Id", &owner)
                .json(&json!({"messages":[{"role":"user","content":text}]}))
                .send()
                .await
                .unwrap();
            assert_eq!(
                response.status().as_u16(),
                if configured { status } else { 503 }
            );
            let saved = server.service().list_active(&owner, 10).await.unwrap();
            if persist && configured {
                assert_eq!(saved.len(), 1);
                assert_eq!(saved[0].content, text);
            } else {
                assert!(saved.is_empty());
            }
        }
    }
    drop(shutdown);
}

#[tokio::test]
async fn standalone_embedding_failure_returns_unavailable_without_writing() {
    use memoria_core::{interfaces::EmbeddingProvider, MemoriaError};
    use std::sync::Arc;

    struct UnavailableEmbedder;
    #[async_trait::async_trait]
    impl EmbeddingProvider for UnavailableEmbedder {
        async fn embed(&self, _: &str) -> Result<Vec<f32>, MemoriaError> {
            Err(MemoriaError::Embedding(
                "synthetic embedding failure".into(),
            ))
        }
        fn dimension(&self) -> usize {
            4
        }
    }

    let key = uuid::Uuid::new_v4().to_string();
    let (model, _shutdown) = memoria_test_utils::spawn_fake_llm(vec![(
        "I prefer tea",
        json!([{"type":"profile","confidence":1.0}]),
    )])
    .await;
    let server = support::multi_db::spawn_api_server(
        "standalone_embed",
        4,
        key.clone(),
        Some(Arc::new(UnavailableEmbedder)),
        Some(model),
        None,
        false,
    )
    .await;
    let owner = uuid::Uuid::new_v4().simple().to_string();
    let response = server
        .client
        .post(format!("{}/v1/observe/standalone", server.base))
        .header("Authorization", format!("Memoria-Owner {key}"))
        .header("X-User-Id", &owner)
        .json(&json!({"messages":[{"role":"user","content":"I prefer tea."}]}))
        .send()
        .await
        .unwrap();
    assert_eq!(response.status().as_u16(), 503);
    assert!(!response
        .text()
        .await
        .unwrap()
        .contains("synthetic embedding failure"));
    assert!(server
        .service()
        .list_active(&owner, 10)
        .await
        .unwrap()
        .is_empty());
}
