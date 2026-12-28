"use client";

import React, { useCallback, useEffect, useState } from "react";
import {
  ApiError,
  askPolicyQuestion,
  CurrentUser,
  PolicyAnswerResponse,
  PolicyDocumentItem,
  PolicySearchResponse,
  fetchPolicyDocuments,
  searchPolicyDocuments,
  uploadPolicyDocument,
  reindexPolicyDocument,
} from "@/lib/api/api";

function fmtDate(value: string) {
  return value ? new Date(value).toLocaleString() : "—";
}

export default function PolicyManagement({
  user,
  onUnauthorized,
}: {
  user: CurrentUser;
  onUnauthorized: () => void;
}) {
  const canManage = user.permissions.includes("policies:manage");
  const canView = user.permissions.includes("policies:view");

  const [documents, setDocuments] = useState<PolicyDocumentItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const [title, setTitle] = useState("");
  const [version, setVersion] = useState("1.0");
  const [file, setFile] = useState<File | null>(null);
  const [uploadBusy, setUploadBusy] = useState(false);
  const [reindexFiles, setReindexFiles] = useState<Record<string, File | null>>({});
  const [reindexBusy, setReindexBusy] = useState<string | null>(null);

  const [query, setQuery] = useState("");
  const [searchLimit, setSearchLimit] = useState(5);
  const [searchBusy, setSearchBusy] = useState(false);
  const [searchResult, setSearchResult] = useState<PolicySearchResponse | null>(null);

  const [assistantQuestion, setAssistantQuestion] = useState("");
  const [assistantBusy, setAssistantBusy] = useState(false);
  const [assistantAnswer, setAssistantAnswer] = useState<PolicyAnswerResponse | null>(null);

  const handleError = useCallback(
    (e: unknown, fallback: string) => {
      if (e instanceof ApiError && e.status === 401) {
        onUnauthorized();
        return;
      }
      setError(e instanceof Error ? e.message : fallback);
    },
    [onUnauthorized]
  );

  const loadDocuments = useCallback(async () => {
    if (!canView) return;
    setLoading(true);
    setError("");
    try {
      const rows = await fetchPolicyDocuments();
      setDocuments(rows);
    } catch (e) {
      handleError(e, "Unable to load policy documents.");
    } finally {
      setLoading(false);
    }
  }, [canView, handleError]);

  useEffect(() => {
    void loadDocuments();
  }, [loadDocuments]);

  async function submitUpload(e: React.FormEvent) {
    e.preventDefault();
    if (!file) {
      setError("Choose a file to upload.");
      return;
    }
    if (!title.trim()) {
      setError("A title is required.");
      return;
    }
    setUploadBusy(true);
    setError("");
    setNotice("");
    try {
      const result = await uploadPolicyDocument(file, title.trim(), version.trim() || "1.0");
      setNotice(
        `Policy '${result.title}' v${result.version} indexed: ${result.chunk_count} chunks, ${result.extracted_chars} chars extracted.`
      );
      setFile(null);
      setTitle("");
      setVersion("1.0");
      await loadDocuments();
    } catch (e) {
      handleError(e, "Could not upload policy document.");
    } finally {
      setUploadBusy(false);
    }
  }

  async function submitReindex(documentId: string) {
    const selectedFile = reindexFiles[documentId];
    if (!selectedFile) {
      setError("Choose the original policy file to re-index.");
      return;
    }
    setReindexBusy(documentId);
    setError("");
    setNotice("");
    try {
      const result = await reindexPolicyDocument(documentId, selectedFile);
      setNotice(`Policy '${result.title}' re-indexed successfully: ${result.chunk_count} chunks rebuilt.`);
      setReindexFiles((current) => ({ ...current, [documentId]: null }));
      await loadDocuments();
    } catch (e) {
      handleError(e, "Could not re-index policy document.");
    } finally {
      setReindexBusy(null);
    }
  }

  async function submitAssistantQuestion(e: React.FormEvent) {
    e.preventDefault();
    if (!assistantQuestion.trim()) return;
    setAssistantBusy(true);
    setError("");
    setAssistantAnswer(null);
    try {
      const result = await askPolicyQuestion(assistantQuestion.trim());
      setAssistantAnswer(result);
    } catch (e) {
      handleError(e, "Policy assistant could not answer this question.");
    } finally {
      setAssistantBusy(false);
    }
  }

  async function submitSearch(e: React.FormEvent) {
    e.preventDefault();
    if (!query.trim()) {
      setError("Enter a search query.");
      return;
    }
    setSearchBusy(true);
    setError("");
    try {
      const result = await searchPolicyDocuments(query.trim(), searchLimit);
      setSearchResult(result);
    } catch (e) {
      handleError(e, "Policy search failed.");
    } finally {
      setSearchBusy(false);
    }
  }

  return (
    <>
      <div className="page-intro">
        <div>
          <h2>Policy intelligence</h2>
          <p>Upload policy documents for hybrid retrieval and search them by meaning or keyword.</p>
        </div>
      </div>

      {error && (
        <div className="alert alert-error">
          <b>Request failed</b>
          <span>{error}</span>
          <button onClick={() => setError("")}>×</button>
        </div>
      )}
      {notice && (
        <div className="alert alert-success">
          <b>Success</b>
          <span>{notice}</span>
          <button onClick={() => setNotice("")}>×</button>
        </div>
      )}

      {canManage && (
        <section className="panel form-panel" style={{ marginBottom: 16 }}>
          <div className="panel-heading">
            <div>
              <h3>Upload policy document</h3>
              <p>Supported formats: PDF, TXT, Markdown, DOCX. Document is chunked, embedded and indexed for retrieval.</p>
            </div>
          </div>
          <form onSubmit={submitUpload}>
            <div className="form-grid">
              <label className="field">
                <span>Title *</span>
                <input value={title} onChange={(e) => setTitle(e.target.value)} placeholder="AP Exception Policy v2" />
              </label>
              <label className="field">
                <span>Version</span>
                <input value={version} onChange={(e) => setVersion(e.target.value)} placeholder="1.0" />
              </label>
              <label className="field">
                <span>File (PDF, TXT, Markdown, DOCX)</span>
                <input
                  type="file"
                  accept=".pdf,.txt,.md,.markdown,.docx"
                  onChange={(e) => setFile(e.target.files?.[0] ?? null)}
                />
              </label>
            </div>
            <div className="form-footer">
              <p>Each upload is tenant-scoped. Re-uploading changed content replaces chunks atomically.</p>
              <button className="button button-primary" type="submit" disabled={uploadBusy || !file || !title.trim()}>
                {uploadBusy ? "Indexing…" : "Upload and index policy"}
              </button>
            </div>
          </form>
        </section>
      )}

      {canView && (
        <>
          <section className="panel">
            <div className="panel-heading">
              <div>
                <h3>Indexed policy documents</h3>
                <p>{documents.length} document(s) in this tenant.</p>
              </div>
              <button className="text-button" onClick={() => void loadDocuments()}>Refresh</button>
            </div>
            {loading ? (
              <div className="loading-bar">
                <span />Loading policy documents
              </div>
            ) : documents.length === 0 ? (
              <div className="empty">
                <div className="empty-mark">—</div>
                <strong>No policy documents indexed</strong>
                <span>Upload a policy document to enable retrieval.</span>
              </div>
            ) : (
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Title</th>
                      <th>Version</th>
                      <th>Filename</th>
                      <th>Status</th>
                      <th>Indexed</th>
                      {canManage && <th>Re-index</th>}
                    </tr>
                  </thead>
                  <tbody>
                    {documents.map((doc) => (
                      <tr key={doc.id}>
                        <td>
                          <b>{doc.title}</b>
                          <small className="sub-id">{doc.id}</small>
                        </td>
                        <td>{doc.version}</td>
                        <td>{doc.filename}</td>
                        <td>
                          <span className={`status ${doc.status === "indexed" ? "status-green" : "status-amber"}`}>
                            {doc.status}
                          </span>
                        </td>
                        <td>{fmtDate(doc.created_at)}</td>
                        {canManage && (
                          <td>
                            <input
                              aria-label={`Replacement file for ${doc.title}`}
                              type="file"
                              accept=".pdf,.txt,.md,.markdown,.docx"
                              onChange={(e) => setReindexFiles((current) => ({
                                ...current,
                                [doc.id]: e.target.files?.[0] ?? null,
                              }))}
                              disabled={reindexBusy !== null}
                            />
                            <button
                              className="text-button"
                              type="button"
                              onClick={() => void submitReindex(doc.id)}
                              disabled={!reindexFiles[doc.id] || reindexBusy !== null}
                            >
                              {reindexBusy === doc.id ? "Re-indexing…" : "Re-index"}
                            </button>
                          </td>
                        )}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section className="panel" style={{ marginTop: 16 }}>
            <div className="panel-heading">
              <div>
                <h3>Ask the policy assistant</h3>
                <p>Ask a question in plain language. Answers are generated only from retrieved policy evidence.</p>
              </div>
            </div>
            <form onSubmit={submitAssistantQuestion}>
              <label className="field">
                <span>Your question</span>
                <textarea
                  aria-label="Ask the policy assistant"
                  value={assistantQuestion}
                  onChange={(e) => setAssistantQuestion(e.target.value)}
                  placeholder="e.g. What approval is required when an invoice exceeds the PO amount?"
                  rows={3}
                  maxLength={1000}
                />
              </label>
              <div className="form-footer">
                <p>Every policy answer must include source citations. Unsupported questions are not guessed.</p>
                <button className="button button-primary" type="submit" disabled={assistantBusy || !assistantQuestion.trim()}>
                  {assistantBusy ? "Preparing answer…" : "Ask policy assistant"}
                </button>
              </div>
            </form>
            {assistantAnswer && (
              <div className="evidence-list" style={{ marginTop: 16 }}>
                <div className="event-row">
                  <b>{assistantAnswer.insufficient_evidence ? "Insufficient policy evidence" : "Answer"}</b>
                  <p style={{ whiteSpace: "pre-wrap" }}>{assistantAnswer.answer}</p>
                </div>
                {assistantAnswer.citations.length > 0 && (
                  <div className="event-row">
                    <b>Sources</b>
                    {assistantAnswer.citations.map((citation) => (
                      <div key={citation.chunk_id} style={{ marginTop: 8 }}>
                        <b>{citation.citation}</b>
                        <span>{citation.filename}{citation.page_numbers.length ? ` · pages ${citation.page_numbers.join(", ")}` : ""}</span>
                        {citation.section && <span>Section: {citation.section}</span>}
                      </div>
                    ))}
                  </div>
                )}
                <p className="muted">Model: {assistantAnswer.model ?? "No model used"} · Status: {assistantAnswer.status.replaceAll("_", " ")}</p>
              </div>
            )}
          </section>

          <section className="panel" style={{ marginTop: 16 }}>
            <div className="panel-heading">
              <div>
                <h3>Search policy documents</h3>
                <p>Hybrid semantic + lexical retrieval with page citations.</p>
              </div>
            </div>
            <form onSubmit={submitSearch} className="toolbar" style={{ marginBottom: 12 }}>
              <input
                aria-label="Policy search query"
                placeholder="e.g. amount variance threshold, duplicate invoice, vendor verification"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                style={{ flex: 1 }}
              />
              <select value={searchLimit} onChange={(e) => setSearchLimit(Number(e.target.value))}>
                <option value={3}>3 results</option>
                <option value={5}>5 results</option>
                <option value={8}>8 results</option>
                <option value={10}>10 results</option>
              </select>
              <button className="button button-primary" type="submit" disabled={searchBusy || !query.trim()}>
                {searchBusy ? "Searching…" : "Search"}
              </button>
            </form>

            {searchResult && (
              <>
                <div className="page-intro" style={{ marginBottom: 8 }}>
                  <div>
                    <h3>Results for: {searchResult.query}</h3>
                    <p>
                      {searchResult.results.length} result(s) · model {searchResult.embedding_model} · {searchResult.embedding_dimensions} dims
                    </p>
                  </div>
                  {searchResult.insufficient_evidence && (
                    <span className="status status-amber">Insufficient evidence</span>
                  )}
                </div>
                {searchResult.results.length === 0 ? (
                  <div className="empty">
                    <div className="empty-mark">—</div>
                    <strong>No matching policy chunks</strong>
                    <span>Try a different query or upload more documents.</span>
                  </div>
                ) : (
                  <div className="evidence-list">
                    {searchResult.results.map((r, i) => (
                      <div className="event-row" key={r.chunk_id}>
                        <b>
                          [{i + 1}] {r.citation}
                        </b>
                        <span>
                          {r.title} v{r.version} · {r.filename} · similarity {r.similarity.toFixed(3)} · sources:{" "}
                          {r.retrieval_sources.join("+") || "none"}
                        </span>
                        {r.section && <p style={{ fontStyle: "italic", marginBottom: 4 }}>Section: {r.section}</p>}
                        {r.page_numbers && r.page_numbers.length > 0 && (
                          <p style={{ fontSize: "11px", color: "#667085", marginBottom: 4 }}>
                            Pages: {r.page_numbers.join(", ")}
                          </p>
                        )}
                        <p style={{ whiteSpace: "pre-wrap" }}>{r.content}</p>
                      </div>
                    ))}
                  </div>
                )}
              </>
            )}
          </section>
        </>
      )}

      {!canView && (
        <div className="alert alert-error">
          <b>Access restricted</b>
          <span>Your role cannot view policy documents.</span>
        </div>
      )}
    </>
  );
}
