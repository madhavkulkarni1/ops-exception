# Conversational policy assistant

The policy assistant adds natural-language answer generation after the existing
tenant-scoped hybrid policy retrieval. It does not replace the retrieval API.

## Runtime configuration

The assistant reuses the same Ollama/OpenAI-compatible chat endpoint configuration
as advisory invoice investigations. The selected model is **qwen3.5:4b-fast**:

- `INVESTIGATION_MODEL_PROVIDER=local_http`
- `INVESTIGATION_MODEL_BASE_URL=http://localhost:11434/v1/chat/completions` (for a backend running on the same machine as Ollama)
- `INVESTIGATION_MODEL_NAME=qwen3.5:4b-fast`
- `INVESTIGATION_MODEL_API_KEY=...` (leave unset for a local Ollama instance)
- `INVESTIGATION_TIMEOUT_SECONDS=60` (recommended starting value for this model)

The URL must be the complete chat-completions endpoint. The service sends a
non-streaming request and, when configured, an HTTP Bearer token. Never commit
the API key.

**Deployment constraint:** `localhost` works only when the backend and Ollama
run on the same machine. The Render backend cannot reach Ollama running on a
developer laptop. To use this model from the deployed app, Ollama must be hosted
at a network address reachable by Render (or the backend must run alongside
Ollama). Do not expose an unauthenticated Ollama port to the public internet.

## API

`POST /v1/policies/ask`

Request:

```json
{
  "question": "What approval is required when an invoice exceeds PO value?"
}
```

The route requires the existing `policies:view` permission. It performs a fresh
tenant-scoped retrieval for each question, then asks the configured chat model
to return an answer and evidence IDs. The backend resolves those IDs against
the retrieved chunks and constructs citation metadata itself.

When retrieval finds no evidence, the endpoint returns a deterministic
`insufficient_evidence` answer without calling the model. When evidence exists
but no model is configured, it returns HTTP 503 rather than pretending that a
natural-language answer was generated.

## Current scope

This milestone is single-turn question answering. Conversation persistence,
follow-up question rewriting, reranking, and claim-level semantic faithfulness
evaluation are later phases. The existing `GET /v1/policies/search` endpoint
continues to expose raw retrieval results for diagnostics.
