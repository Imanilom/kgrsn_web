import { useEffect, useMemo, useRef, useState } from "react";
import { getApiErrorMessage, supplierApi } from "@/lib/api";

const INITIAL_NEW_SUPPLIER = {
  nama: "",
  kontak: "",
  kategori: "",
  kode: "",
  alamat: "",
  nama_bank: "",
  rekening: "",
};

const normalizeSupplierName = (name = "") => name
  .normalize("NFKD")
  .replace(/[\u0300-\u036f]/g, "")
  .toLowerCase()
  .replace(/[^a-z0-9]/g, "");

export default function SupplierPicker({
  suppliers = [],
  value,
  fallbackName = "",
  onChange,
  onSupplierCreated,
  disabled = false,
  allowCreate = true,
  placeholder = "Pilih atau cari supplier...",
  compact = false,
}) {
  const [open, setOpen] = useState(false);
  const [search, setSearch] = useState("");
  const [showCreateModal, setShowCreateModal] = useState(false);
  const [showAdvanced, setShowAdvanced] = useState(false);
  const [newSupplier, setNewSupplier] = useState(INITIAL_NEW_SUPPLIER);
  const [creating, setCreating] = useState(false);
  const [createError, setCreateError] = useState("");

  const containerRef = useRef(null);
  const dropdownRef = useRef(null);
  const searchInputRef = useRef(null);
  const namaInputRef = useRef(null);
  const [menuStyle, setMenuStyle] = useState(null);

  const selectedSupplier = useMemo(() => {
    if (value == null || value === "") return null;
    return suppliers.find((s) => String(s.id) === String(value)) || null;
  }, [suppliers, value]);

  const filteredSuppliers = useMemo(() => {
    const term = search.trim().toLowerCase();
    if (!term) return suppliers;
    const normalizedTerm = normalizeSupplierName(term);
    return suppliers.filter((s) =>
      [s.nama, s.kode, s.kategori, s.kontak]
        .filter(Boolean)
        .some((field) =>
          String(field).toLowerCase().includes(term)
          || (normalizedTerm && normalizeSupplierName(String(field)).includes(normalizedTerm))
        )
    );
  }, [suppliers, search]);

  const hasExactMatch = useMemo(() => {
    const term = normalizeSupplierName(search.trim());
    if (!term) return true;
    return suppliers.some((s) => normalizeSupplierName(s.nama || "") === term);
  }, [suppliers, search]);

  useEffect(() => {
    if (!open) {
      setMenuStyle(null);
      return undefined;
    }
    const updatePosition = () => {
      const rect = containerRef.current?.getBoundingClientRect();
      if (!rect) return;
      const spaceBelow = window.innerHeight - rect.bottom;
      const openUpward = spaceBelow < 240 && rect.top > spaceBelow;
      setMenuStyle({
        position: "fixed",
        left: Math.max(8, Math.min(rect.left, window.innerWidth - Math.max(rect.width, 250) - 8)),
        width: Math.max(rect.width, 240),
        maxWidth: "calc(100vw - 16px)",
        ...(openUpward
          ? { bottom: window.innerHeight - rect.top + 4 }
          : { top: rect.bottom + 4 }),
        zIndex: 1050,
      });
    };
    updatePosition();
    const handleOutside = (event) => {
      if (
        containerRef.current && !containerRef.current.contains(event.target)
        && (!dropdownRef.current || !dropdownRef.current.contains(event.target))
      ) {
        setOpen(false);
      }
    };
    document.addEventListener("mousedown", handleOutside);
    window.addEventListener("resize", updatePosition);
    window.addEventListener("scroll", updatePosition, true);
    return () => {
      document.removeEventListener("mousedown", handleOutside);
      window.removeEventListener("resize", updatePosition);
      window.removeEventListener("scroll", updatePosition, true);
    };
  }, [open]);

  useEffect(() => {
    if (open) {
      const timer = setTimeout(() => searchInputRef.current?.focus(), 20);
      return () => clearTimeout(timer);
    }
    setSearch("");
  }, [open]);

  useEffect(() => {
    if (showCreateModal) {
      const timer = setTimeout(() => namaInputRef.current?.focus(), 20);
      return () => clearTimeout(timer);
    }
  }, [showCreateModal]);

  const openCreateModal = (prefillName = "") => {
    setNewSupplier({ ...INITIAL_NEW_SUPPLIER, nama: prefillName });
    setCreateError("");
    setShowAdvanced(false);
    setOpen(false);
    setShowCreateModal(true);
  };

  const handleSelect = (supplier) => {
    setOpen(false);
    onChange?.(supplier ? supplier.id : null, supplier || null);
  };

  const handleCreateSubmit = async (event) => {
    event.preventDefault();
    const nama = newSupplier.nama.trim();
    if (!nama) {
      setCreateError("Nama supplier wajib diisi");
      return;
    }

    setCreating(true);
    setCreateError("");
    try {
      const payload = {
        nama,
        kontak: newSupplier.kontak.trim() || null,
        kategori: newSupplier.kategori.trim() || null,
        kode: newSupplier.kode.trim() || null,
        alamat: newSupplier.alamat.trim() || null,
        nama_bank: newSupplier.nama_bank.trim() || null,
        rekening: newSupplier.rekening.trim() || null,
      };
      const res = await supplierApi.create(payload);
      const created = res.data;
      onSupplierCreated?.(created);
      onChange?.(created.id, created);
      setShowCreateModal(false);
      setNewSupplier(INITIAL_NEW_SUPPLIER);
    } catch (err) {
      setCreateError(getApiErrorMessage(err, "Gagal menambahkan supplier baru"));
    } finally {
      setCreating(false);
    }
  };

  const displayLabel = selectedSupplier?.nama || (value != null && value !== "" ? fallbackName || "Supplier terpilih" : "");

  return (
    <div ref={containerRef} style={{ position: "relative", width: "100%" }}>
      <div style={{ display: "flex", gap: 4, alignItems: "center" }}>
        <button
          type="button"
          className="form-control"
          disabled={disabled}
          onClick={() => !disabled && setOpen((prev) => !prev)}
          style={{
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            gap: 8,
            textAlign: "left",
            cursor: disabled ? "not-allowed" : "pointer",
            padding: compact ? "6px 10px" : "8px 12px",
            fontSize: compact ? 12 : 13,
            background: disabled ? "#f8fafc" : "white",
            color: displayLabel ? "var(--color-text)" : "var(--color-muted)",
            borderColor: open ? "var(--color-primary)" : undefined,
          }}
        >
          <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", flex: 1 }}>
            {displayLabel || placeholder}
          </span>
          <span style={{ fontSize: 10, color: "var(--color-muted)", flexShrink: 0 }}>▾</span>
        </button>

        {displayLabel && !disabled && (
          <button
            type="button"
            title="Hapus pilihan supplier"
            aria-label="Hapus pilihan supplier"
            onClick={() => handleSelect(null)}
            style={{
              border: "1px solid var(--color-border)",
              background: "#f8fafc",
              color: "#64748b",
              borderRadius: 6,
              padding: compact ? "5px 8px" : "7px 9px",
              fontSize: 11,
              cursor: "pointer",
              flexShrink: 0,
            }}
          >
            ✕
          </button>
        )}
      </div>

      {open && (
        <div
          ref={dropdownRef}
          style={{
            ...(menuStyle || {
              position: "absolute",
              top: "calc(100% + 4px)",
              left: 0,
              right: 0,
              minWidth: 240,
              zIndex: 1050,
            }),
            background: "white",
            border: "1px solid var(--color-border)",
            borderRadius: 10,
            boxShadow: "0 12px 28px rgba(15, 23, 42, 0.14)",
            overflow: "hidden",
          }}
        >
          <div style={{ padding: 8, borderBottom: "1px solid var(--color-border)", background: "#f8fafc" }}>
            <input
              ref={searchInputRef}
              type="text"
              className="form-control"
              placeholder="Cari nama / kategori supplier..."
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Escape") setOpen(false);
              }}
              style={{ padding: "6px 10px", fontSize: 12 }}
            />
          </div>

          <div style={{ maxHeight: 210, overflowY: "auto" }}>
            {filteredSuppliers.length === 0 ? (
              <div style={{ padding: "12px 12px", fontSize: 12, color: "var(--color-muted)", textAlign: "center" }}>
                Supplier tidak ditemukan
              </div>
            ) : (
              filteredSuppliers.map((supplier) => {
                const isSelected = String(supplier.id) === String(value);
                return (
                  <button
                    key={supplier.id}
                    type="button"
                    onClick={() => handleSelect(supplier)}
                    style={{
                      width: "100%",
                      textAlign: "left",
                      border: "none",
                      borderBottom: "1px solid #f1f5f9",
                      padding: "8px 12px",
                      cursor: "pointer",
                      background: isSelected ? "rgba(99,102,241,0.08)" : "white",
                      display: "flex",
                      justifyContent: "space-between",
                      alignItems: "center",
                      gap: 8,
                    }}
                  >
                    <div style={{ minWidth: 0 }}>
                      <div style={{ fontSize: 12.5, fontWeight: isSelected ? 700 : 600, color: "#0f172a", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                        {supplier.nama}
                      </div>
                      {(supplier.kategori || supplier.kontak) && (
                        <div style={{ fontSize: 10.5, color: "var(--color-muted)" }}>
                          {[supplier.kategori, supplier.kontak].filter(Boolean).join(" · ")}
                        </div>
                      )}
                    </div>
                    {isSelected && <span style={{ color: "var(--color-primary)", fontWeight: 700, fontSize: 12 }}>✓</span>}
                  </button>
                );
              })
            )}
          </div>

          {allowCreate && (
            <div style={{ borderTop: "1px solid var(--color-border)", background: "#f8fafc", padding: 6 }}>
              {search.trim() && !hasExactMatch ? (
                <button
                  type="button"
                  onClick={() => openCreateModal(search.trim())}
                  style={{
                    width: "100%",
                    border: "1px dashed #6366f1",
                    background: "rgba(99,102,241,0.08)",
                    color: "#4338ca",
                    borderRadius: 7,
                    padding: "7px 10px",
                    fontSize: 12,
                    fontWeight: 700,
                    cursor: "pointer",
                    textAlign: "left",
                  }}
                >
                  + Tambah supplier "{search.trim()}"
                </button>
              ) : (
                <button
                  type="button"
                  onClick={() => openCreateModal("")}
                  style={{
                    width: "100%",
                    border: "1px dashed #94a3b8",
                    background: "white",
                    color: "#334155",
                    borderRadius: 7,
                    padding: "7px 10px",
                    fontSize: 12,
                    fontWeight: 600,
                    cursor: "pointer",
                    textAlign: "left",
                  }}
                >
                  + Tambah supplier baru
                </button>
              )}
            </div>
          )}
        </div>
      )}

      {showCreateModal && (
        <div className="modal-overlay" style={{ zIndex: 1100 }} onClick={() => !creating && setShowCreateModal(false)}>
          <div className="modal" style={{ maxWidth: 460 }} onClick={(e) => e.stopPropagation()}>
            <div className="modal-header">
              <div>
                <div className="modal-title">+ Tambah Supplier Baru</div>
                <div style={{ fontSize: 12, color: "var(--color-muted)", marginTop: 2 }}>
                  Supplier baru langsung tersimpan ke master & terpilih otomatis.
                </div>
              </div>
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                disabled={creating}
                onClick={() => setShowCreateModal(false)}
              >
                ✕
              </button>
            </div>
            <form onSubmit={handleCreateSubmit}>
              <div className="modal-body" style={{ display: "flex", flexDirection: "column", gap: 12 }}>
                {createError && (
                  <div className="alert alert-error" style={{ marginBottom: 0 }}>
                    {createError}
                  </div>
                )}

                <div>
                  <label className="form-label">Nama Supplier *</label>
                  <input
                    ref={namaInputRef}
                    className="form-control"
                    placeholder="Contoh: Toko Beras Makmur / Pak Budi Sayur"
                    value={newSupplier.nama}
                    onChange={(e) => setNewSupplier((prev) => ({ ...prev, nama: e.target.value }))}
                    required
                  />
                </div>

                <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10 }}>
                  <div>
                    <label className="form-label">Kontak / No. WA</label>
                    <input
                      className="form-control"
                      placeholder="0812..."
                      value={newSupplier.kontak}
                      onChange={(e) => setNewSupplier((prev) => ({ ...prev, kontak: e.target.value }))}
                    />
                  </div>
                  <div>
                    <label className="form-label">Kategori</label>
                    <input
                      className="form-control"
                      placeholder="Sayur, Daging, Sembako..."
                      value={newSupplier.kategori}
                      onChange={(e) => setNewSupplier((prev) => ({ ...prev, kategori: e.target.value }))}
                    />
                  </div>
                </div>

                <button
                  type="button"
                  onClick={() => setShowAdvanced((prev) => !prev)}
                  style={{
                    background: "none",
                    border: "none",
                    padding: 0,
                    textAlign: "left",
                    color: "var(--color-primary)",
                    fontSize: 12,
                    fontWeight: 600,
                    cursor: "pointer",
                  }}
                >
                  {showAdvanced ? "▾ Sembunyikan detail tambahan" : "▸ Tambah kode, alamat, atau rekening (opsional)"}
                </button>

                {showAdvanced && (
                  <div style={{ display: "flex", flexDirection: "column", gap: 10, padding: 10, background: "#f8fafc", borderRadius: 8, border: "1px solid var(--color-border)" }}>
                    <div>
                      <label className="form-label">Kode Supplier (Opsional)</label>
                      <input
                        className="form-control"
                        placeholder="Kosongkan untuk kode otomatis (SUP...)"
                        value={newSupplier.kode}
                        onChange={(e) => setNewSupplier((prev) => ({ ...prev, kode: e.target.value }))}
                      />
                    </div>
                    <div>
                      <label className="form-label">Alamat</label>
                      <input
                        className="form-control"
                        placeholder="Alamat / lokasi pasar"
                        value={newSupplier.alamat}
                        onChange={(e) => setNewSupplier((prev) => ({ ...prev, alamat: e.target.value }))}
                      />
                    </div>
                    <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10 }}>
                      <div>
                        <label className="form-label">Nama Bank</label>
                        <input
                          className="form-control"
                          placeholder="BCA, BRI, Mandiri..."
                          value={newSupplier.nama_bank}
                          onChange={(e) => setNewSupplier((prev) => ({ ...prev, nama_bank: e.target.value }))}
                        />
                      </div>
                      <div>
                        <label className="form-label">No. Rekening</label>
                        <input
                          className="form-control"
                          placeholder="Nomor rekening"
                          value={newSupplier.rekening}
                          onChange={(e) => setNewSupplier((prev) => ({ ...prev, rekening: e.target.value }))}
                        />
                      </div>
                    </div>
                  </div>
                )}
              </div>

              <div className="modal-footer">
                <button
                  type="button"
                  className="btn btn-ghost"
                  disabled={creating}
                  onClick={() => setShowCreateModal(false)}
                >
                  Batal
                </button>
                <button type="submit" className="btn btn-primary" disabled={creating}>
                  {creating ? "Menyimpan..." : "✔ Simpan & Pilih Supplier"}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
}

