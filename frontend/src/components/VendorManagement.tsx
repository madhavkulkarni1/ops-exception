"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  ApiError,
  CurrentUser,
  createVendor,
  downloadVendorDocument,
  fetchVendorDocuments,
  fetchVendorPerformance,
  fetchVendorTransactions,
  fetchVendors,
  setVendorStatus,
  setVendorVerification,
  updateVendor,
  uploadVendorDocument,
  verifyVendorDocument,
} from "@/lib/api/api";
import {
  EMPTY_VENDOR_FORM,
  VendorDocument,
  VendorFormErrors,
  VendorFormValues,
  VendorPerformance,
  VendorProfile,
  VendorTransactions,
  filterVendors,
  statusTone,
  validateVendorForm,
  vendorFormToPayload,
  vendorProfileToForm,
} from "@/lib/vendors";

function money(amount: string, currency: string) {
  const n = Number(amount);
  return Number.isFinite(n)
    ? `${currency} ${n.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
    : `${currency} ${amount}`;
}

function dateText(value: string | null) {
  return value ? new Date(value).toLocaleString() : "—";
}

function StatusBadge({ value }: { value: string }) {
  return <span className={statusTone(value)}>{value.replaceAll("_", " ") || "unknown"}</span>;
}

function toBase64(buffer: ArrayBuffer): string {
  const bytes = new Uint8Array(buffer);
  let binary = "";
  for (let i = 0; i < bytes.length; i += 1) binary += String.fromCharCode(bytes[i]);
  return btoa(binary);
}

export default function VendorManagement({
  user,
  onUnauthorized,
  onVendorCreated,
}: {
  user: CurrentUser;
  onUnauthorized: () => void;
  onVendorCreated?: () => void;
}) {
  const canManage = user.permissions.includes("b2b:manage");
  const [vendors, setVendors] = useState<VendorProfile[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [query, setQuery] = useState("");
  const [statusFilter, setStatusFilter] = useState("all");
  const [verificationFilter, setVerificationFilter] = useState("all");

  const [selectedId, setSelectedId] = useState("");
  const [detailLoading, setDetailLoading] = useState(false);
  const [documents, setDocuments] = useState<VendorDocument[]>([]);
  const [transactions, setTransactions] = useState<VendorTransactions | null>(null);
  const [performance, setPerformance] = useState<VendorPerformance | null>(null);

  const [showCreate, setShowCreate] = useState(false);
  const [createForm, setCreateForm] = useState<VendorFormValues>(EMPTY_VENDOR_FORM);
  const [createErrors, setCreateErrors] = useState<VendorFormErrors>({});
  const [editForm, setEditForm] = useState<VendorFormValues>(EMPTY_VENDOR_FORM);
  const [editErrors, setEditErrors] = useState<VendorFormErrors>({});
  const [busy, setBusy] = useState(false);

  const [documentType, setDocumentType] = useState("registration_certificate");
  const [documentFile, setDocumentFile] = useState<File | null>(null);
  const [documentError, setDocumentError] = useState("");

  const selected = useMemo(
    () => (selectedId ? vendors.find((v) => v.id === selectedId) ?? null : null),
    [vendors, selectedId]
  );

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

  const loadVendors = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const rows = await fetchVendors();
      setVendors(rows);
      setSelectedId((current) => {
        if (rows.length === 0) return "";
        if (current && rows.some((row) => row.id === current)) return current;
        return rows[0].id;
      });
    } catch (e) {
      handleError(e, "Unable to load vendors.");
    } finally {
      setLoading(false);
    }
  }, [handleError]);

  useEffect(() => {
    void loadVendors();
  }, [loadVendors]);

  // Load the selected vendor's related records from their real endpoints.

  const loadVendorDetail = useCallback(
    async (vendorId: string) => {
      if (!vendorId) {
        setDocuments([]);
        setTransactions(null);
        setPerformance(null);
        return;
      }
      setDetailLoading(true);
      setDocumentError("");
      try {
        const [docs, tx, perf] = await Promise.all([
          fetchVendorDocuments(vendorId),
          fetchVendorTransactions(vendorId),
          fetchVendorPerformance(vendorId),
        ]);
        setDocuments(docs);
        setTransactions(tx);
        setPerformance(perf);
      } catch (e) {
        if (e instanceof ApiError && e.status === 401) onUnauthorized();
        else setDocumentError(e instanceof Error ? e.message : "Unable to load vendor details.");
      } finally {
        setDetailLoading(false);
      }
    },
    [onUnauthorized]
  );

  useEffect(() => {
    setEditForm(selected ? vendorProfileToForm(selected) : EMPTY_VENDOR_FORM);
    setEditErrors({});
    setDocumentError("");
    if (selected) void loadVendorDetail(selected.id);
    else {
      setDocuments([]);
      setTransactions(null);
      setPerformance(null);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedId, selected?.entity_code, selected?.name]);

  const visibleVendors = useMemo(
    () =>
      filterVendors(vendors, {
        q: query,
        status: statusFilter,
        verificationStatus: verificationFilter,
      }),
    [vendors, query, statusFilter, verificationFilter]
  );

  async function refreshSelected(vendorId: string) {
    await loadVendors();
    await loadVendorDetail(vendorId);
  }

  async function submitCreate(e: React.FormEvent) {
    e.preventDefault();
    const errors = validateVendorForm(createForm);
    setCreateErrors(errors);
    if (Object.keys(errors).length > 0) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const created = await createVendor(vendorFormToPayload(createForm));
      setNotice(`Vendor ${created.entity_code} created.`);
      setShowCreate(false);
      setCreateForm(EMPTY_VENDOR_FORM);
      setCreateErrors({});
      await loadVendors();
      setSelectedId(created.id);
      onVendorCreated?.();
    } catch (e) {
      handleError(e, "Could not create vendor.");
    } finally {
      setBusy(false);
    }
  }

  async function submitEdit(e: React.FormEvent) {
    e.preventDefault();
    if (!selected) return;
    const errors = validateVendorForm(editForm);
    setEditErrors(errors);
    if (Object.keys(errors).length > 0) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const updated = await updateVendor(selected.id, vendorFormToPayload(editForm));
      setNotice(`Vendor ${updated.entity_code} updated.`);
      await refreshSelected(updated.id);
    } catch (e) {
      handleError(e, "Could not update vendor.");
    } finally {
      setBusy(false);
    }
  }

  async function changeVerification(status: "verified" | "rejected" | "pending_review") {
    if (!selected) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const updated = await setVendorVerification(selected.id, status);
      setNotice(`Vendor ${updated.entity_code} verification is now ${updated.verification_status.replaceAll("_", " ")}.`);
      await refreshSelected(selected.id);
    } catch (e) {
      handleError(e, "Could not update verification status.");
    } finally {
      setBusy(false);
    }
  }

  async function changeStatus(action: "suspend" | "activate") {
    if (!selected) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const updated = await setVendorStatus(selected.id, action);
      setNotice(`Vendor ${updated.entity_code} is now ${updated.status}.`);
      await refreshSelected(selected.id);
    } catch (e) {
      handleError(e, "Could not update vendor status.");
    } finally {
      setBusy(false);
    }
  }

  async function submitDocument(e: React.FormEvent) {
    e.preventDefault();
    if (!selected) return;
    if (!documentFile) {
      setDocumentError("Choose a file to upload.");
      return;
    }
    if (!documentType.trim()) {
      setDocumentError("Document type is required.");
      return;
    }
    setBusy(true);
    setError("");
    setNotice("");
    setDocumentError("");
    try {
      const buffer = await documentFile.arrayBuffer();
      const uploaded = await uploadVendorDocument(selected.id, {
        document_type: documentType.trim(),
        original_filename: documentFile.name,
        content_base64: toBase64(buffer),
      });
      setNotice(`Document '${uploaded.original_filename}' uploaded.`);
      setDocumentFile(null);
      await refreshSelected(selected.id);
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) onUnauthorized();
      else setDocumentError(e instanceof Error ? e.message : "Could not upload document.");
    } finally {
      setBusy(false);
    }
  }

  async function verifyDocument(documentId: string, status: "verified" | "rejected") {
    if (!selected) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await verifyVendorDocument(selected.id, documentId, status);
      setNotice(`Document marked ${status}.`);
      await refreshSelected(selected.id);
    } catch (e) {
      handleError(e, "Could not verify document.");
    } finally {
      setBusy(false);
    }
  }

  async function viewDocument(documentId: string) {
    if (!selected) return;
    setError("");
    try {
      const blob = await downloadVendorDocument(selected.id, documentId);
      const url = URL.createObjectURL(blob);
      window.open(url, "_blank", "noopener,noreferrer");
      window.setTimeout(() => URL.revokeObjectURL(url), 60_000);
    } catch (e) {
      handleError(e, "Could not open document.");
    }
  }

  return (
    <>
      <div className="page-intro">
        <div>
          <h2>Vendor directory</h2>
          <p>Buy-side suppliers only. Distributors are managed separately and never appear here.</p>
        </div>
        {canManage && (
          <button
            className="button button-primary"
            onClick={() => {
              setShowCreate((v) => !v);
              setCreateErrors({});
            }}
          >
            {showCreate ? "Close form" : "＋ Register New Vendor"}
          </button>
        )}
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

      {showCreate && canManage && (
        <section className="panel form-panel" style={{ marginBottom: 16 }}>
          <div className="panel-heading">
            <div>
              <h3>Register vendor</h3>
              <p>Vendor code, registration number and tax ID must be unique in this tenant.</p>
            </div>
          </div>
          <form onSubmit={submitCreate}>
            <div className="form-grid">
              <label className="field">
                <span>Vendor code *</span>
                <input
                  value={createForm.entity_code}
                  onChange={(e) => setCreateForm({ ...createForm, entity_code: e.target.value })}
                  placeholder="V005"
                />
                {createErrors.entity_code && <small className="field-error">{createErrors.entity_code}</small>}
              </label>
              <label className="field">
                <span>Vendor name *</span>
                <input
                  value={createForm.name}
                  onChange={(e) => setCreateForm({ ...createForm, name: e.target.value })}
                />
                {createErrors.name && <small className="field-error">{createErrors.name}</small>}
              </label>
              <label className="field">
                <span>Contact name</span>
                <input
                  value={createForm.contact_name}
                  onChange={(e) => setCreateForm({ ...createForm, contact_name: e.target.value })}
                />
                {createErrors.contact_name && <small className="field-error">{createErrors.contact_name}</small>}
              </label>
              <label className="field">
                <span>Contact email</span>
                <input
                  type="email"
                  value={createForm.contact_email}
                  onChange={(e) => setCreateForm({ ...createForm, contact_email: e.target.value })}
                />
                {createErrors.contact_email && <small className="field-error">{createErrors.contact_email}</small>}
              </label>
              <label className="field">
                <span>Contact phone</span>
                <input
                  value={createForm.contact_phone}
                  onChange={(e) => setCreateForm({ ...createForm, contact_phone: e.target.value })}
                />
                {createErrors.contact_phone && <small className="field-error">{createErrors.contact_phone}</small>}
              </label>
              <label className="field">
                <span>Registration number</span>
                <input
                  value={createForm.registration_number}
                  onChange={(e) => setCreateForm({ ...createForm, registration_number: e.target.value })}
                />
                {createErrors.registration_number && (
                  <small className="field-error">{createErrors.registration_number}</small>
                )}
              </label>
              <label className="field">
                <span>Tax ID</span>
                <input
                  value={createForm.tax_id}
                  onChange={(e) => setCreateForm({ ...createForm, tax_id: e.target.value })}
                />
                {createErrors.tax_id && <small className="field-error">{createErrors.tax_id}</small>}
              </label>
              <label className="field">
                <span>Address</span>
                <input
                  value={createForm.address}
                  onChange={(e) => setCreateForm({ ...createForm, address: e.target.value })}
                />
              </label>
            </div>
            <div className="form-footer">
              <p>New vendors start as active with verification pending review.</p>
              <button className="button button-primary" type="submit" disabled={busy}>
                Create vendor
              </button>
            </div>
          </form>
        </section>
      )}

      <section className="panel">
        <div className="toolbar">
          <input
            aria-label="Search vendors"
            placeholder="Search code, name, contact, registration or tax ID…"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
          <select
            aria-label="Vendor status filter"
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value)}
          >
            <option value="all">All statuses</option>
            <option value="active">Active</option>
            <option value="suspended">Suspended</option>
          </select>
          <select
            aria-label="Vendor verification filter"
            value={verificationFilter}
            onChange={(e) => setVerificationFilter(e.target.value)}
          >
            <option value="all">All verification</option>
            <option value="verified">Verified</option>
            <option value="pending_review">Pending review</option>
            <option value="rejected">Rejected</option>
          </select>
          <span className="result-count">
            {loading ? "Loading vendors…" : `${visibleVendors.length} vendors`}
          </span>
        </div>
        {loading ? (
          <div className="loading-bar">
            <span />
            Loading vendor directory
          </div>
        ) : visibleVendors.length === 0 ? (
          <div className="empty">
            <div className="empty-mark">—</div>
            <strong>No matching vendors</strong>
            <span>Try another search or filter.</span>
          </div>
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Code</th>
                  <th>Vendor</th>
                  <th>Status</th>
                  <th>Verification</th>
                  <th>Contact</th>
                  <th>Purchase orders</th>
                  <th>Supplier invoices</th>
                  <th>Exceptions</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {visibleVendors.map((vendor) => (
                  <tr
                    key={vendor.id}
                    className={selectedId === vendor.id ? "row-selected" : ""}
                    onClick={() => setSelectedId(vendor.id)}
                    style={{ cursor: "pointer" }}
                  >
                    <td>
                      <b>{vendor.entity_code || "—"}</b>
                    </td>
                    <td>
                      {vendor.name}
                      <small className="sub-id">{vendor.id}</small>
                    </td>
                    <td>
                      <StatusBadge value={vendor.status} />
                    </td>
                    <td>
                      <StatusBadge value={vendor.verification_status} />
                    </td>
                    <td>
                      {vendor.contact_name || vendor.contact_email || "—"}
                      {vendor.contact_email && vendor.contact_name && (
                        <small className="sub-id">{vendor.contact_email}</small>
                      )}
                    </td>
                    <td>{vendor.purchase_orders}</td>
                    <td>{vendor.supplier_invoices}</td>
                    <td>{vendor.exception_count}</td>
                    <td>
                      <button className="row-link" onClick={() => setSelectedId(vendor.id)}>
                        Open →
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {selected && (
        <section className="panel detail-panel">
          <div className="panel-heading">
            <div>
              <h3>
                {selected.entity_code} · {selected.name}
              </h3>
              <p>
                {selected.verification_status.replaceAll("_", " ")} · {selected.status} · created{" "}
                {new Date(selected.created_at).toLocaleDateString()}
              </p>
            </div>
            <div className="decision-actions" style={{ marginTop: 0 }}>
              <StatusBadge value={selected.status} />
              <StatusBadge value={selected.verification_status} />
            </div>
          </div>

          {canManage && (
            <div className="decision-actions" style={{ marginBottom: 14 }}>
              {selected.verification_status !== "verified" && (
                <button
                  className="button button-primary"
                  disabled={busy}
                  onClick={() => void changeVerification("verified")}
                >
                  Mark verified
                </button>
              )}
              {selected.verification_status !== "pending_review" && (
                <button
                  className="button button-secondary"
                  disabled={busy}
                  onClick={() => void changeVerification("pending_review")}
                >
                  Reset to pending review
                </button>
              )}
              {selected.status === "active" ? (
                <button
                  className="button button-danger"
                  disabled={busy}
                  onClick={() => void changeStatus("suspend")}
                >
                  Suspend vendor
                </button>
              ) : (
                <button
                  className="button button-primary"
                  disabled={busy}
                  onClick={() => void changeStatus("activate")}
                >
                  Activate vendor
                </button>
              )}
            </div>
          )}

          <div className="detail-grid">
            <div className="detail-card">
              <h4>Vendor profile</h4>
              {canManage ? (
                <form onSubmit={submitEdit}>
                  <div className="form-grid">
                    <label className="field">
                      <span>Vendor code *</span>
                      <input
                        value={editForm.entity_code}
                        onChange={(e) => setEditForm({ ...editForm, entity_code: e.target.value })}
                      />
                      {editErrors.entity_code && <small className="field-error">{editErrors.entity_code}</small>}
                    </label>
                    <label className="field">
                      <span>Vendor name *</span>
                      <input
                        value={editForm.name}
                        onChange={(e) => setEditForm({ ...editForm, name: e.target.value })}
                      />
                      {editErrors.name && <small className="field-error">{editErrors.name}</small>}
                    </label>
                    <label className="field">
                      <span>Contact name</span>
                      <input
                        value={editForm.contact_name}
                        onChange={(e) => setEditForm({ ...editForm, contact_name: e.target.value })}
                      />
                    </label>
                    <label className="field">
                      <span>Contact email</span>
                      <input
                        type="email"
                        value={editForm.contact_email}
                        onChange={(e) => setEditForm({ ...editForm, contact_email: e.target.value })}
                      />
                      {editErrors.contact_email && <small className="field-error">{editErrors.contact_email}</small>}
                    </label>
                    <label className="field">
                      <span>Contact phone</span>
                      <input
                        value={editForm.contact_phone}
                        onChange={(e) => setEditForm({ ...editForm, contact_phone: e.target.value })}
                      />
                    </label>
                    <label className="field">
                      <span>Registration number</span>
                      <input
                        value={editForm.registration_number}
                        onChange={(e) => setEditForm({ ...editForm, registration_number: e.target.value })}
                      />
                      {editErrors.registration_number && (
                        <small className="field-error">{editErrors.registration_number}</small>
                      )}
                    </label>
                    <label className="field">
                      <span>Tax ID</span>
                      <input
                        value={editForm.tax_id}
                        onChange={(e) => setEditForm({ ...editForm, tax_id: e.target.value })}
                      />
                      {editErrors.tax_id && <small className="field-error">{editErrors.tax_id}</small>}
                    </label>
                    <label className="field">
                      <span>Address</span>
                      <input
                        value={editForm.address}
                        onChange={(e) => setEditForm({ ...editForm, address: e.target.value })}
                      />
                    </label>
                  </div>
                  <div className="form-footer">
                    <p>Profile changes are recorded in the vendor activity log.</p>
                    <button className="button button-primary" type="submit" disabled={busy}>
                      Save profile
                    </button>
                  </div>
                </form>
              ) : (
                <dl className="detail-list">
                  <div>
                    <dt>Vendor code</dt>
                    <dd>{selected.entity_code || "—"}</dd>
                  </div>
                  <div>
                    <dt>Name</dt>
                    <dd>{selected.name}</dd>
                  </div>
                  <div>
                    <dt>Contact</dt>
                    <dd>{selected.contact_name || "—"}</dd>
                  </div>
                  <div>
                    <dt>Email</dt>
                    <dd>{selected.contact_email || "—"}</dd>
                  </div>
                  <div>
                    <dt>Phone</dt>
                    <dd>{selected.contact_phone || "—"}</dd>
                  </div>
                  <div>
                    <dt>Registration</dt>
                    <dd>{selected.registration_number || "—"}</dd>
                  </div>
                  <div>
                    <dt>Tax ID</dt>
                    <dd>{selected.tax_id || "—"}</dd>
                  </div>
                  <div>
                    <dt>Address</dt>
                    <dd>{selected.address || "—"}</dd>
                  </div>
                </dl>
              )}
            </div>

            <div className="detail-card">
              <h4>Activity log</h4>
              {selected.activity.length === 0 ? (
                <p className="muted">No recorded vendor actions yet.</p>
              ) : (
                <div className="evidence-list">
                  {selected.activity.map((event) => (
                    <div className="event-row" key={event.id}>
                      <b>{event.action.replaceAll("_", " ")}</b>
                      <span>
                        {event.actor} · {dateText(event.created_at)}
                      </span>
                      <p>{event.detail}</p>
                    </div>
                  ))}
                </div>
              )}
            </div>

            <div className="detail-card detail-span-2">
              <h4>Vendor documents</h4>
              {documentError && (
                <div className="alert alert-error">
                  <b>Document error</b>
                  <span>{documentError}</span>
                  <button onClick={() => setDocumentError("")}>×</button>
                </div>
              )}
              {canManage && (
                <form onSubmit={submitDocument} className="vendor-upload-row">
                  <label className="field">
                    <span>Document type</span>
                    <select value={documentType} onChange={(e) => setDocumentType(e.target.value)}>
                      <option value="registration_certificate">Registration certificate</option>
                      <option value="tax_certificate">Tax certificate</option>
                      <option value="bank_verification">Bank verification</option>
                      <option value="contract">Contract</option>
                      <option value="other">Other</option>
                    </select>
                  </label>
                  <label className="field">
                    <span>File (PDF, image, text or Word)</span>
                    <input
                      type="file"
                      accept=".pdf,.png,.jpg,.jpeg,.webp,.txt,.doc,.docx"
                      onChange={(e) => setDocumentFile(e.target.files?.[0] ?? null)}
                    />
                  </label>
                  <button className="button button-primary" type="submit" disabled={busy}>
                    Upload document
                  </button>
                </form>
              )}
              {detailLoading ? (
                <div className="loading-bar">
                  <span />
                  Loading vendor records
                </div>
              ) : documents.length === 0 ? (
                <p className="muted">No documents uploaded for this vendor.</p>
              ) : (
                <div className="table-wrap">
                  <table>
                    <thead>
                      <tr>
                        <th>Document</th>
                        <th>Type</th>
                        <th>Uploaded</th>
                        <th>Uploaded by</th>
                        <th>Verification</th>
                        <th />
                      </tr>
                    </thead>
                    <tbody>
                      {documents.map((doc) => (
                        <tr key={doc.id}>
                          <td>
                            <b>{doc.original_filename || "Unnamed document"}</b>
                          </td>
                          <td>{doc.document_type.replaceAll("_", " ")}</td>
                          <td>{dateText(doc.uploaded_at)}</td>
                          <td>{doc.uploaded_by}</td>
                          <td>
                            <StatusBadge value={doc.verification_status} />
                          </td>
                          <td>
                            <div className="decision-actions" style={{ marginTop: 0 }}>
                              <button
                                className="row-link"
                                onClick={() => void viewDocument(doc.id)}
                              >
                                View
                              </button>
                              {canManage && doc.verification_status !== "verified" && (
                                <button
                                  className="row-link"
                                  disabled={busy}
                                  onClick={() => void verifyDocument(doc.id, "verified")}
                                >
                                  Verify
                                </button>
                              )}
                              {canManage && doc.verification_status !== "rejected" && (
                                <button
                                  className="row-link"
                                  disabled={busy}
                                  onClick={() => void verifyDocument(doc.id, "rejected")}
                                >
                                  Reject
                                </button>
                              )}
                            </div>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>

            <div className="detail-card detail-span-2">
              <h4>Vendor performance</h4>
              {!performance ? (
                <p className="muted">{detailLoading ? "Loading performance…" : "No performance data available."}</p>
              ) : (
                <>
                  <div className="metric-grid vendor-metrics">
                    <div className="metric-card">
                      <div className="metric-top">
                        <span>Purchase orders</span>
                        <i>▤</i>
                      </div>
                      <strong>{performance.purchase_orders}</strong>
                      <small>
                        {performance.purchase_volume_by_currency.length === 0
                          ? "No purchase volume"
                          : performance.purchase_volume_by_currency
                              .map((item) => money(item.amount, item.currency))
                              .join(" · ")}
                      </small>
                    </div>
                    <div className="metric-card">
                      <div className="metric-top">
                        <span>Supplier invoices</span>
                        <i>▧</i>
                      </div>
                      <strong>{performance.supplier_invoices}</strong>
                      <small>
                        {performance.supplier_invoice_value_by_currency.length === 0
                          ? "No invoice value"
                          : performance.supplier_invoice_value_by_currency
                              .map((item) => money(item.amount, item.currency))
                              .join(" · ")}
                      </small>
                    </div>
                    <div className="metric-card">
                      <div className="metric-top">
                        <span>Goods receipts</span>
                        <i>◫</i>
                      </div>
                      <strong>{performance.goods_receipts}</strong>
                      <small>Accepted {performance.accepted_qty} · Rejected {performance.rejected_qty}</small>
                    </div>
                    <div className="metric-card">
                      <div className="metric-top">
                        <span>Exceptions</span>
                        <i>⚑</i>
                      </div>
                      <strong>{performance.exceptions_total}</strong>
                      <small>
                        {performance.exception_rate === null
                          ? "No transaction-based rate available"
                          : `${(performance.exception_rate * 100).toFixed(1)}% of transactions · ${performance.exceptions_open} open`}
                      </small>
                    </div>
                  </div>
                  {!performance.has_transactions && (
                    <p className="muted">
                      This vendor has no purchase orders or supplier invoices yet. Only recorded data is shown.
                    </p>
                  )}
                </>
              )}
            </div>

            <div className="detail-card detail-span-2">
              <h4>Vendor transaction history</h4>
              {!transactions ? (
                <p className="muted">{detailLoading ? "Loading transactions…" : "No transaction data available."}</p>
              ) : (
                <div className="vendor-history">
                  <h5>Purchase orders</h5>
                  {transactions.purchase_orders.length === 0 ? (
                    <p className="muted">No purchase orders for this vendor.</p>
                  ) : (
                    <div className="table-wrap">
                      <table>
                        <thead>
                          <tr>
                            <th>PO number</th>
                            <th>Status</th>
                            <th>Order date</th>
                            <th>Expected date</th>
                            <th>Amount</th>
                          </tr>
                        </thead>
                        <tbody>
                          {transactions.purchase_orders.map((po) => (
                            <tr key={po.id}>
                              <td>
                                <b>{po.po_number}</b>
                              </td>
                              <td>
                                <StatusBadge value={po.status} />
                              </td>
                              <td>{dateText(po.order_date)}</td>
                              <td>{dateText(po.expected_date)}</td>
                              <td className="amount-cell">{money(po.total_amount, po.currency)}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}

                  <h5>Goods receipts</h5>
                  {transactions.goods_receipts.length === 0 ? (
                    <p className="muted">No goods receipts for this vendor.</p>
                  ) : (
                    <div className="table-wrap">
                      <table>
                        <thead>
                          <tr>
                            <th>GRN number</th>
                            <th>Purchase order</th>
                            <th>Status</th>
                            <th>Receipt date</th>
                          </tr>
                        </thead>
                        <tbody>
                          {transactions.goods_receipts.map((grn) => (
                            <tr key={grn.id}>
                              <td>
                                <b>{grn.grn_number}</b>
                              </td>
                              <td>{grn.po_number || grn.po_id}</td>
                              <td>
                                <StatusBadge value={grn.status} />
                              </td>
                              <td>{dateText(grn.receipt_date)}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}

                  <h5>Supplier invoices</h5>
                  {transactions.supplier_invoices.length === 0 ? (
                    <p className="muted">No supplier invoices for this vendor.</p>
                  ) : (
                    <div className="table-wrap">
                      <table>
                        <thead>
                          <tr>
                            <th>Bill</th>
                            <th>Supplier invoice</th>
                            <th>Purchase order</th>
                            <th>Amount</th>
                            <th>Status</th>
                            <th>Match</th>
                            <th>Invoice date</th>
                          </tr>
                        </thead>
                        <tbody>
                          {transactions.supplier_invoices.map((inv) => (
                            <tr key={inv.invoice_id}>
                              <td>
                                <b>{inv.bill_number ?? "—"}</b>
                                <small className="sub-id">{inv.invoice_id}</small>
                              </td>
                              <td>{inv.supplier_invoice_number || "—"}</td>
                              <td>{inv.po_number || "—"}</td>
                              <td className="amount-cell">{money(inv.amount, inv.currency)}</td>
                              <td>
                                <StatusBadge value={inv.status} />
                              </td>
                              <td>
                                {inv.match_status ? <StatusBadge value={inv.match_status} /> : "—"}
                              </td>
                              <td>{dateText(inv.invoice_date)}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </div>
              )}
            </div>
          </div>
        </section>
      )}
    </>
  );
}
