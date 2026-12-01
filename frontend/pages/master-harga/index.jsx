import { useEffect, useState } from "react";
import { hargaApi, itemApi, configApi } from "@/lib/api";
import { formatRupiah, formatDate } from "@/components/Layout";
import { useCurrentUser } from "@/lib/useCurrentUser";

export default function MasterHargaPage() {
  const user = useCurrentUser();
  const [harga, setHarga] = useState([]);
  const [items, setItems] = useState([]);
  const [loading, setLoading] = useState(true);
  const [showModal, setShowModal] = useState(false);
  const [search, setSearch] = useState("");
  const [form, setForm] = useState({ item_id: "", harga_beli: "", harga_jual: "", supplier: "", berlaku_dari: new Date().toISOString().slice(0, 10) });
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [success, setSuccess] = useState("");

  // Inline editing state
  const [editingId, setEditingId] = useState(null);
  const [editHargaBeli, setEditHargaBeli] = useState("");
  const [editHargaJual, setEditHargaJual] = useState("");
  const [editSupplier, setEditSupplier] = useState("");
  const [editBerlakuDari, setEditBerlakuDari] = useState("");
  const [margin, setMargin] = useState(15);
  const [updating, setUpdating] = useState(false);
  const [selectedIds, setSelectedIds] = useState([]);

  const load = () => {
    setLoading(true);
    setSelectedIds([]);
    Promise.all([hargaApi.current(), itemApi.list(), configApi.getMargin().catch(() => 15)])
      .then(([h, i, m]) => { 
        setHarga(h.data); 
        setItems(i.data); 
        setMargin(m);
      })
      .catch(console.error)
      .finally(() => setLoading(false));
  };

  useEffect(() => {
    load();
  }, []);

  const canEditPrices = user?.role !== "auditor";
  const canDeletePrices = ["admin", "super_admin"].includes(user?.role);

  const handleSave = async () => {
    if (!form.item_id || !form.harga_beli || !form.harga_jual) { setError("Item, harga beli, dan harga jual wajib diisi"); return; }
    setSaving(true); setError("");
    try {
      await hargaApi.create({
        item_id: parseInt(form.item_id),
        harga_beli: parseFloat(form.harga_beli),
        harga_jual: parseFloat(form.harga_jual),
        supplier: form.supplier,
        berlaku_dari: form.berlaku_dari,
      });
      setSuccess("✅ Harga berhasil diupdate!");
      setShowModal(false);
      setForm({ item_id: "", harga_beli: "", harga_jual: "", supplier: "", berlaku_dari: new Date().toISOString().slice(0, 10) });
      load();
    } catch (err) {
      setError(err.response?.data?.detail || "Gagal menyimpan");
    } finally {
      setSaving(false);
    }
  };

  const startEdit = (h) => {
    setEditingId(h.id);
    setEditHargaBeli(h.harga_beli);
    setEditHargaJual(h.harga_jual);
    setEditSupplier(h.supplier || "");
    setEditBerlakuDari(h.berlaku_dari);
    setError(""); setSuccess("");
  };

  const cancelEdit = () => {
    setEditingId(null);
    setEditHargaBeli("");
    setEditHargaJual("");
    setEditSupplier("");
    setEditBerlakuDari("");
  };

  const handleUpdate = async (id) => {
    if (!editHargaBeli || parseFloat(editHargaBeli) <= 0 || !editHargaJual) { 
      setError("Harga tidak valid"); 
      return; 
    }
    setUpdating(true); setError(""); setSuccess("");
    try {
      await hargaApi.update(id, {
        harga_beli: parseFloat(editHargaBeli),
        harga_jual: parseFloat(editHargaJual),
        supplier: editSupplier,
        berlaku_dari: editBerlakuDari,
      });
      setSuccess("✅ Harga berhasil diupdate!");
      setEditingId(null);
      load();
    } catch (err) {
      setError(err.response?.data?.detail || "Gagal mengupdate harga");
    } finally {
      setUpdating(false);
    }
  };

  const handleDelete = async (id, nama) => {
    if (!window.confirm(`Yakin ingin menghapus harga untuk item ${nama}?\nItem ini tidak akan muncul lagi di dropdown.`)) return;
    try {
      await hargaApi.delete(id);
      setSuccess(`✅ Harga untuk ${nama} berhasil dihapus!`);
      load();
    } catch (err) {
      setError(err.response?.data?.detail || "Gagal menghapus harga");
    }
  };

  const handleBulkDelete = async () => {
    if (!selectedIds.length) return;
    if (!window.confirm(`Yakin ingin menonaktifkan ${selectedIds.length} harga/item terpilih?`)) return;
    try {
      await hargaApi.bulkDelete({ ids: selectedIds });
      setSuccess(`✅ ${selectedIds.length} item berhasil dinonaktifkan!`);
      load();
    } catch (err) {
      setError(err.response?.data?.detail || "Gagal menghapus batch");
    }
  };

  const toggleSelectAll = (e) => {
    if (e.target.checked) setSelectedIds(filtered.map(h => h.id));
    else setSelectedIds([]);
  };

  const toggleSelect = (id) => {
    setSelectedIds(prev => prev.includes(id) ? prev.filter(i => i !== id) : [...prev, id]);
  };

  const filtered = search
    ? harga.filter(h => h.item?.nama_item?.toLowerCase().includes(search.toLowerCase()) || h.supplier?.toLowerCase().includes(search.toLowerCase()))
    : harga;

  return (
    <div>
      <div className="page-header">
        <div>
          <h1 className="page-title">Master Harga</h1>
          <p className="page-subtitle">Kelola harga beli & jual manual per item</p>
        </div>
        {canEditPrices && <button className="btn btn-primary" onClick={() => setShowModal(true)}>+ Update Harga</button>}
      </div>

      {success && <div className="alert alert-success">{success}</div>}
      {error && <div className="alert alert-error">{error}</div>}

      <div className="card" style={{ marginBottom: 20, background: "linear-gradient(135deg, #6366f1 0%, #4f46e5 100%)", border: "none" }}>
        <div style={{ display: "flex", alignItems: "center", gap: 16 }}>
          <div style={{ fontSize: 36 }}>💡</div>
          <div>
            <div style={{ color: "white", fontWeight: 700, fontSize: 16 }}>Input Harga Jual Manual</div>
            <div style={{ color: "rgba(255,255,255,0.85)", fontSize: 14, marginTop: 4 }}>
              Sistem tidak lagi menghitung harga jual secara otomatis. Anda dapat menentukan <strong>Harga Jual</strong> kustom untuk setiap item secara bebas.
            </div>
          </div>
        </div>
      </div>

      <div className="card">
        <div className="filter-bar" style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
          <div className="search-box">
            <span className="search-box-icon">🔍</span>
            <input placeholder="Cari item atau supplier..." value={search} onChange={e => setSearch(e.target.value)} />
          </div>
          {canDeletePrices && selectedIds.length > 0 && (
            <button className="btn btn-ghost" style={{ color: "#ef4444" }} onClick={handleBulkDelete}>
              🗑️ Hapus Terpilih ({selectedIds.length})
            </button>
          )}
        </div>

        {loading ? (
          <div className="loading-overlay"><div className="spinner" style={{ width: 32, height: 32 }}></div></div>
        ) : filtered.length === 0 ? (
          <div className="empty-state">
            <div className="empty-state-icon">💰</div>
            <div className="empty-state-title">Belum ada data harga</div>
            <div className="empty-state-sub">Klik "Update Harga" untuk menambahkan harga item</div>
          </div>
        ) : (
          <div className="table-wrapper">
            <table>
              <thead>
                <tr>
                  {canDeletePrices && <th style={{ width: 40, textAlign: "center" }}>
                    <input type="checkbox" onChange={toggleSelectAll} checked={filtered.length > 0 && selectedIds.length === filtered.length} />
                  </th>}
                  <th>Item</th>
                  <th>Kategori</th>
                  <th>Supplier</th>
                  <th style={{ textAlign: "right" }}>Harga Beli</th>
                  <th style={{ textAlign: "right" }}>Harga Jual</th>
                  <th style={{ textAlign: "right" }}>Keuntungan</th>
                  <th>Berlaku Dari</th>
                  {canEditPrices && <th style={{ textAlign: "center" }}>Aksi</th>}
                </tr>
              </thead>
              <tbody>
                {filtered.map(h => {
                  const isEditing = editingId === h.id;
                  const hargaBeliNum = isEditing ? (parseFloat(editHargaBeli) || 0) : parseFloat(h.harga_beli);
                  const estimasiJualNum = isEditing ? (parseFloat(editHargaJual) || 0) : parseFloat(h.harga_jual);
                  const keuntungan = estimasiJualNum - hargaBeliNum;
                  const marginReal = hargaBeliNum > 0 ? ((keuntungan / hargaBeliNum) * 100).toFixed(1) : 0;

                  return (
                    <tr key={h.id} style={{ background: isEditing ? "rgba(99,102,241,0.04)" : "none" }}>
                      {canDeletePrices && <td style={{ textAlign: "center" }}>
                        <input type="checkbox" checked={selectedIds.includes(h.id)} onChange={() => toggleSelect(h.id)} />
                      </td>}
                      <td>
                        <div style={{ fontWeight: 600 }}>{h.item?.nama_item}</div>
                        <div style={{ fontSize: 11, color: "var(--color-muted)" }}>{h.item?.satuan}</div>
                      </td>
                      <td><span className="badge badge-draft">{h.item?.kategori || "-"}</span></td>
                      <td>
                        {isEditing ? (
                          <input 
                            className="form-control" 
                            style={{ width: "140px", padding: "6px 8px", fontSize: "13px" }}
                            value={editSupplier} 
                            onChange={e => setEditSupplier(e.target.value)} 
                          />
                        ) : (
                          h.supplier || "-"
                        )}
                      </td>
                      <td style={{ textAlign: "right" }}>
                        {isEditing ? (
                          <input 
                            type="number" 
                            className="form-control" 
                            style={{ width: "100px", display: "inline-block", padding: "6px 8px", fontSize: "13px", textAlign: "right" }}
                            value={editHargaBeli} 
                            onChange={e => setEditHargaBeli(e.target.value)} 
                          />
                        ) : (
                          <span className="rupiah">{formatRupiah(h.harga_beli)}</span>
                        )}
                      </td>
                      <td style={{ textAlign: "right" }}>
                        {isEditing ? (
                          <input 
                            type="number" 
                            className="form-control" 
                            style={{ width: "100px", display: "inline-block", padding: "6px 8px", fontSize: "13px", textAlign: "right", color: "var(--color-success)" }}
                            value={editHargaJual} 
                            onChange={e => setEditHargaJual(e.target.value)} 
                          />
                        ) : (
                          <span className="rupiah" style={{ color: "var(--color-success)" }}>{formatRupiah(h.harga_jual)}</span>
                        )}
                      </td>
                      <td style={{ textAlign: "right", color: "var(--color-primary)" }}>
                        <span className="rupiah">{formatRupiah(keuntungan)}</span>
                        <div style={{ fontSize: 10, color: "var(--color-muted)" }}>
                          {marginReal}%
                        </div>
                      </td>
                      <td>
                        {isEditing ? (
                          <input 
                            type="date" 
                            className="form-control" 
                            style={{ width: "140px", padding: "6px 8px", fontSize: "13px" }}
                            value={editBerlakuDari} 
                            onChange={e => setEditBerlakuDari(e.target.value)} 
                          />
                        ) : (
                          formatDate(h.berlaku_dari)
                        )}
                      </td>
                      {canEditPrices && <td style={{ textAlign: "center" }}>
                        {isEditing ? (
                          <div style={{ display: "flex", gap: 6, justifyContent: "center" }}>
                            <button className="btn btn-success btn-sm" onClick={() => handleUpdate(h.id)} disabled={updating}>✓</button>
                            <button className="btn btn-ghost btn-sm" onClick={cancelEdit}>✕</button>
                          </div>
                        ) : (
                          <div style={{ display: "flex", gap: 4, justifyContent: "center" }}>
                            <button className="btn btn-ghost btn-sm" onClick={() => startEdit(h)}>✏️ Edit</button>
                            {canDeletePrices && <button className="btn btn-ghost btn-sm" onClick={() => handleDelete(h.id, h.item?.nama_item)} style={{ color: "#ef4444" }}>🗑️ Hapus</button>}
                          </div>
                        )}
                      </td>}
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {/* Update Harga Modal */}
      {showModal && (
        <div className="modal-overlay" onClick={() => setShowModal(false)}>
          <div className="modal" onClick={e => e.stopPropagation()}>
            <div className="modal-header">
              <div className="modal-title">💰 Update Harga Item</div>
              <button className="btn btn-ghost btn-sm" onClick={() => setShowModal(false)}>✕</button>
            </div>
            <div className="modal-body">
              {error && <div className="alert alert-error">{error}</div>}
              <div className="form-group">
                <label className="form-label">Item *</label>
                <select className="form-control" value={form.item_id}
                  onChange={e => setForm({ ...form, item_id: e.target.value })}>
                  <option value="">-- Pilih Item --</option>
                  {items.map(i => <option key={i.id} value={i.id}>{i.nama_item} ({i.satuan})</option>)}
                </select>
              </div>

              <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12, marginBottom: 16 }}>
                <div className="form-group">
                  <label className="form-label">Harga Beli (Rp) *</label>
                  <input className="form-control" type="number" placeholder="Contoh: 10000"
                    value={form.harga_beli} onChange={e => setForm({ ...form, harga_beli: e.target.value })} />
                </div>
                <div className="form-group">
                  <label className="form-label">Harga Jual (Rp) *</label>
                  <input className="form-control" type="number" placeholder="Contoh: 12500"
                    value={form.harga_jual} onChange={e => setForm({ ...form, harga_jual: e.target.value })} />
                </div>
              </div>

              <div className="form-grid">
                <div className="form-group">
                  <label className="form-label">Supplier</label>
                  <input className="form-control" placeholder="Nama supplier" value={form.supplier}
                    onChange={e => setForm({ ...form, supplier: e.target.value })} />
                </div>
                <div className="form-group">
                  <label className="form-label">Berlaku Dari *</label>
                  <input className="form-control" type="date" value={form.berlaku_dari}
                    onChange={e => setForm({ ...form, berlaku_dari: e.target.value })} />
                </div>
              </div>
            </div>
            <div className="modal-footer">
              <button className="btn btn-ghost" onClick={() => setShowModal(false)}>Batal</button>
              <button className="btn btn-primary" onClick={handleSave} disabled={saving}>
                {saving ? <span className="spinner"></span> : "💾 Simpan Harga"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

MasterHargaPage.title = "Master Harga";
MasterHargaPage.subtitle = "Kelola harga beli & jual item";

