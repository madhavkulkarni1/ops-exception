# Conversational policy assistant

The policy assistant adds natural-language answer generation after the existing
tenant-scoped hybrid policy retrieval. It does not replace the retrieval API.

## Runtime configuration

The assistant reuses the optional OpenAI-compatible chat model configuration
already used by advisory invoice investigations:

- `INVESTIGATION_MODEL_PROVIDER=local_http`
- `INVESTIGATION_MODEL_BASE_URL=https://your-provider.example/v1/chat/completions`
- `INVESTIGATION_MODEL_NAME=your-chat-model`
- `INVESTIGATION_MODEL_API_KEY=...` (optional for local models; required by hosted providers)
- `INVESTIGATION_TIMEOUT_SECONDS=30` (recommended starting value)

The URL must be the complete chat-completions endpoint. The service sends a
non-streaming request and, when configured, an HTTP Bearer token. Never commit
the API key. Configure it as a secret environment variable in Render.

For a local Ollama-compatible server, the backend must be able to reach that
server over the network. A laptop's `localhost` is not reachable from Render.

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
