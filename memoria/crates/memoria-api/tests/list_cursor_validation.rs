//! Regression test for GET /v1/memories silently ignoring an invalid cursor.
//!
//! Run (requires DATABASE_URL):
//!   cargo test -p memoria-api --test list_cursor_validation -- --nocapture
mod support;

use serde_json::Value;

async fn spawn_server() -> (String, reqwest::Client, support::multi_db::ApiTestServer) {
    let server = support::multi_db::spawn_api_server(
        "list_cursor_validation",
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
async fn list_rejects_invalid_cursor_instead_of_returning_first_page() {
    let (base, client, _server) = spawn_server().await;
    let uid = format!("list_cursor_{}", uuid::Uuid::new_v4().simple());
    for i in 0..3 {
        let r = client
            .post(format!("{base}/v1/memories"))
            .header("X-User-Id", &uid)
            .json(&serde_json::json!({"content": format!("cursor regression memory {i}")}))
            .send()
            .await
            .unwrap();
        assert_eq!(r.status(), 201);
    }

    let first: Value = client
        .get(format!("{base}/v1/memories?limit=1"))
        .header("X-User-Id", &uid)
        .send()
        .await
        .unwrap()
        .json()
        .await
        .unwrap();
    let cursor = first["next_cursor"].as_str().expect("next_cursor");
    let r = client
        .get(format!("{base}/v1/memories?limit=1&cursor={cursor}"))
        .header("X-User-Id", &uid)
        .send()
        .await
        .unwrap();
    assert_eq!(r.status(), 200, "valid cursor must keep working");
    let second: Value = r.json().await.unwrap();
    assert_ne!(
        second["items"][0]["memory_id"],
        first["items"][0]["memory_id"]
    );

    for invalid in ["not-a-cursor", "", "%20", "12345"] {
        let r = client
            .get(format!("{base}/v1/memories?limit=1&cursor={invalid}"))
            .header("X-User-Id", &uid)
            .send()
            .await
            .unwrap();
        let status = r.status();
        let body = r.text().await.unwrap();
        assert_eq!(status, 422, "cursor {invalid:?} must be rejected: {body}");
        assert!(
            body.contains("cursor must be a 32-character hexadecimal memory_id"),
            "{body}"
        );
    }
}
