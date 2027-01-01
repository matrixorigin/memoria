//! Regression test for GET /v1/memories returning an empty list for an invalid memory_type.
//!
//! Run (requires DATABASE_URL):
//!   cargo test -p memoria-api --test list_memory_type_validation -- --nocapture
mod support;

use serde_json::Value;

async fn spawn_server() -> (String, reqwest::Client, support::multi_db::ApiTestServer) {
    let server = support::multi_db::spawn_api_server(
        "list_memory_type_validation",
        std::env::var("EMBEDDING_DIM")
            .ok()
            .and_then(|s| s.parse().ok())
            .unwrap_or(1024),
        String::new(),
        None,
        None,
        None,
        false,
    )
    .await;
    (server.base.clone(), server.client.clone(), server)
}

#[tokio::test]
async fn list_rejects_invalid_memory_type_instead_of_returning_empty_list() {
    let (base, client, _server) = spawn_server().await;
    let uid = format!("list_type_{}", uuid::Uuid::new_v4().simple());
    let r = client
        .post(format!("{base}/v1/memories"))
        .header("X-User-Id", &uid)
        .json(
            &serde_json::json!({"content": "memory type filter target", "memory_type": "semantic"}),
        )
        .send()
        .await
        .unwrap();
    assert_eq!(r.status(), 201);

    for valid in ["memory_type=semantic", "memory_type=", "limit=10"] {
        let r = client
            .get(format!("{base}/v1/memories?{valid}"))
            .header("X-User-Id", &uid)
            .send()
            .await
            .unwrap();
        assert_eq!(r.status(), 200, "{valid} must keep working");
        let body: Value = r.json().await.unwrap();
        assert_eq!(body["items"].as_array().unwrap().len(), 1, "{valid}");
    }

    for invalid in ["bogus", "Semantic"] {
        let r = client
            .get(format!("{base}/v1/memories?memory_type={invalid}"))
            .header("X-User-Id", &uid)
            .send()
            .await
            .unwrap();
        let status = r.status();
        let body = r.text().await.unwrap();
        assert_eq!(
            status, 422,
            "memory_type={invalid} must be rejected: {body}"
        );
    }
}
