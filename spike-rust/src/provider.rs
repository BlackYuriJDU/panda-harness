//! Provider abstraction: deterministic script for CI and an OpenAI-compatible
//! HTTP client for the real wire shape.

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use thiserror::Error;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ChatMessage {
    pub role: String,
    pub content: String,
}

impl ChatMessage {
    pub fn system(content: impl Into<String>) -> Self {
        Self {
            role: "system".into(),
            content: content.into(),
        }
    }

    pub fn user(content: impl Into<String>) -> Self {
        Self {
            role: "user".into(),
            content: content.into(),
        }
    }

    pub fn assistant(content: impl Into<String>) -> Self {
        Self {
            role: "assistant".into(),
            content: content.into(),
        }
    }

    pub fn tool(content: impl Into<String>) -> Self {
        Self {
            role: "tool".into(),
            content: content.into(),
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ToolCall {
    pub id: String,
    pub name: String,
    pub arguments: Value,
}

#[derive(Debug, Clone, Default)]
pub struct Completion {
    pub content: String,
    pub tool_calls: Vec<ToolCall>,
}

#[derive(Debug, Error)]
pub enum ProviderError {
    #[error("http error: {0}")]
    Http(String),
    #[error("invalid response: {0}")]
    Response(String),
}

pub trait Provider {
    fn complete(
        &mut self,
        messages: &[ChatMessage],
        tools: &[Value],
    ) -> Result<Completion, ProviderError>;
}

/// Two `session_note` calls followed by a final answer, mirroring the Python
/// bench `tool-loop` case (3 steps, 2 tool calls).
#[derive(Debug, Default)]
pub struct ScriptedProvider {
    step: usize,
}

impl Provider for ScriptedProvider {
    fn complete(
        &mut self,
        _messages: &[ChatMessage],
        _tools: &[Value],
    ) -> Result<Completion, ProviderError> {
        self.step += 1;
        match self.step {
            1 | 2 => Ok(Completion {
                content: String::new(),
                tool_calls: vec![ToolCall {
                    id: format!("call_{}", self.step),
                    name: "session_note".into(),
                    arguments: json!({"message": format!("spike note {}", self.step)}),
                }],
            }),
            _ => Ok(Completion {
                content: "spike done".into(),
                tool_calls: Vec::new(),
            }),
        }
    }
}

pub struct HttpProvider {
    client: reqwest::blocking::Client,
    base_url: String,
    model: String,
    api_key: String,
}

impl HttpProvider {
    pub fn new(base_url: impl Into<String>, model: impl Into<String>, api_key: String) -> Self {
        Self {
            client: reqwest::blocking::Client::new(),
            base_url: base_url.into(),
            model: model.into(),
            api_key,
        }
    }

    pub fn request_body(messages: &[ChatMessage], tools: &[Value], model: &str) -> Value {
        json!({
            "model": model,
            "messages": messages
                .iter()
                .map(|message| json!({"role": message.role, "content": message.content}))
                .collect::<Vec<_>>(),
            "tools": tools,
            "stream": false,
        })
    }

    pub fn parse_response(value: &Value) -> Result<Completion, ProviderError> {
        let message = value
            .pointer("/choices/0/message")
            .ok_or_else(|| ProviderError::Response("missing choices[0].message".into()))?;
        let content = message
            .get("content")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string();
        let mut tool_calls = Vec::new();
        if let Some(items) = message.get("tool_calls").and_then(Value::as_array) {
            for item in items {
                let id = item
                    .get("id")
                    .and_then(Value::as_str)
                    .unwrap_or("call")
                    .to_string();
                let function = item.get("function").unwrap_or(&Value::Null);
                let name = function
                    .get("name")
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .to_string();
                let raw = function
                    .get("arguments")
                    .and_then(Value::as_str)
                    .unwrap_or("{}");
                let arguments =
                    serde_json::from_str(raw).unwrap_or_else(|_| json!({"raw": raw}));
                tool_calls.push(ToolCall {
                    id,
                    name,
                    arguments,
                });
            }
        }
        Ok(Completion {
            content,
            tool_calls,
        })
    }
}

impl Provider for HttpProvider {
    fn complete(
        &mut self,
        messages: &[ChatMessage],
        tools: &[Value],
    ) -> Result<Completion, ProviderError> {
        let body = Self::request_body(messages, tools, &self.model);
        let url = format!("{}/chat/completions", self.base_url.trim_end_matches('/'));
        let response = self
            .client
            .post(url)
            .bearer_auth(&self.api_key)
            .json(&body)
            .send()
            .map_err(|error| ProviderError::Http(error.to_string()))?
            .error_for_status()
            .map_err(|error| ProviderError::Http(error.to_string()))?
            .json::<Value>()
            .map_err(|error| ProviderError::Response(error.to_string()))?;
        Self::parse_response(&response)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::{Read, Write};
    use std::net::TcpListener;
    use std::thread;

    #[test]
    fn scripted_provider_matches_the_bench_shape() {
        let mut provider = ScriptedProvider::default();
        let first = provider.complete(&[], &[]).unwrap();
        assert_eq!(first.tool_calls.len(), 1);
        assert_eq!(first.tool_calls[0].name, "session_note");
        let second = provider.complete(&[], &[]).unwrap();
        assert_eq!(second.tool_calls.len(), 1);
        let third = provider.complete(&[], &[]).unwrap();
        assert!(third.tool_calls.is_empty());
        assert_eq!(third.content, "spike done");
    }

    #[test]
    fn http_provider_parses_openai_shape() {
        let listener = TcpListener::bind("127.0.0.1:0").expect("bind");
        let address = listener.local_addr().expect("address");
        let handle = thread::spawn(move || {
            let (mut stream, _) = listener.accept().expect("accept");
            let mut buffer = [0_u8; 8192];
            let _ = stream.read(&mut buffer);
            let body = r#"{"choices":[{"message":{"content":"hi","tool_calls":[]}}]}"#;
            let response = format!(
                "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
                body.len(),
                body
            );
            stream.write_all(response.as_bytes()).expect("write");
        });
        let mut provider = HttpProvider::new(format!("http://{address}"), "model", "key".into());
        let completion = provider
            .complete(&[ChatMessage::user("hello")], &[])
            .expect("completion");
        assert_eq!(completion.content, "hi");
        assert!(completion.tool_calls.is_empty());
        handle.join().expect("server");
    }

    #[test]
    fn request_body_carries_the_tools() {
        let body = HttpProvider::request_body(
            &[ChatMessage::system("sys"), ChatMessage::user("hi")],
            &[json!({"type": "function"})],
            "model",
        );
        assert_eq!(body["tools"].as_array().map(Vec::len), Some(1));
        assert_eq!(body["messages"].as_array().map(Vec::len), Some(2));
    }
}
