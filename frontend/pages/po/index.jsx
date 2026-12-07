import { useEffect, useState } from "react";
import { poApi, dapurApi, supplierApi } from "@/lib/api";
import { formatRupiah, formatDate, StatusBadge } from "@/components/Layout";
import Link from "next/link";

const getTodayDateInputValue = () => {
  const today = new Date();
  const month = String(today.getMonth() + 1).padStart(2, "0");
  const day = String(today.getDate()).padStart(2, "0");
  return `${today.getFullYear()}-${month}-${day}`;
};

export default function POPage() {
  const [pos, setPos] = useState([]);
  const [dapur, setDapur] = useState([]);
  const [loading, setLoading] = useState(true);
  const [filter, setFilter] = useState({
    tanggal_po: getTodayDateInputValue(),
    dapur_id: "",
    status: "",
    search: "",
    jenis_po: "",
  });
  const [error, setError] = useState("");
  const [user, setUser] = useState(null);
  const [syncingAll, setSyncingAll] = useState(false);
  const [showMarketlist, setShowMarketlist] = useState(false);
  const [mlForm, setMlForm] = useState({
    tanggal: new Date().toISOString().slice(0, 10),
    dapur_id: "",
    mode: "marketlist",
    supplier_id: "",
  });
  const [supplierList, setSupplierList] = useState([]);
  const [supplierListLoaded, setSupplierListLoaded] = useState(false);
  const [supplierLoadError, setSupplierLoadError] = useState("");
  const [marketlistError, setMarketlistError] = useState("");
  const [downloading, setDownloading] = useState(false);
  const [exportingPdf, setExportingPdf] = useState(false);
  const [printingBulk, setPrintingBulk] = useState(false);
  const [selectedPos, setSelectedPos] = useState([]);
  const [pagination, setPagination] = useState({ page: 1, total: 0, total_pages: 1, size: 50 });
  const [currentPage, setCurrentPage] = useState(1);

  useEffect(() => {
    try {
      const u = JSON.parse(localStorage.getItem("user"));
      setUser(u);
    } catch {}
  }, []);
  const isAdmin = ["admin", "super_admin"].includes(user?.role);
  const canInputPO = ["admin_koperasi"].includes(user?.role);
  const canApprove = ["super_admin", "admin"].includes(user?.role);
  const canViewHealth = ["super_admin", "admin", "finance"].includes(user?.role);
  const canManageSupplierReceipts = [
    "super_admin", "admin", "admin_koperasi", "finance", "akuntan",
  ].includes(user?.role);
  const canGenerateSupplierWeek = [
    "super_admin", "admin", "admin_koperasi", "finance", "akuntan",
  ].includes(user?.role);

  useEffect(() => {
    if (
      !showMarketlist
      || mlForm.mode !== "supplier_week"
      || supplierListLoaded
      || !canGenerateSupplierWeek
    ) return;
    supplierApi.list({ is_active: true })
      .then(response => setSupplierList(response.data))
      .catch(err => setSupplierLoadError(err.response?.data?.detail || "Gagal memuat daftar supplier"))
      .finally(() => setSupplierListLoaded(true));
  }, [showMarketlist, mlForm.mode, supplierListLoaded, canGenerateSupplierWeek]);

  const load = async (page = currentPage) => {
    setLoading(true);
    try {
      const params = { page, limit: 50 };
      if (filter.tanggal_po) params.tanggal_po = filter.tanggal_po;
      if (filter.dapur_id) params.dapur_id = filter.dapur_id;
      if (filter.status) params.status = filter.status;
      if (filter.jenis_po) params.jenis_po = filter.jenis_po;
      if (filter.search) params.search = filter.search;
      const res = await poApi.list(params);
      const body = res.data;
      setPos(body.data || []);
      setPagination({ page: body.page, total: body.total, total_pages: body.total_pages, size: body.size });
    } catch (err) {
      setError("Gagal memuat data PO");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    dapurApi.list({ is_active: true }).then(r => setDapur(r.data)).catch(console.error);
  }, []);

  useEffect(() => {
    setCurrentPage(1);
    load(1);
  }, [
    filter.tanggal_po,
    filter.dapur_id,
    filter.status,
    filter.jenis_po,
    filter.search,
    canViewHealth,
  ]);

  const handleApprove = async (id) => {
    if (!confirm("Approve PO ini?")) return;
    try {
      await poApi.approve(id);
      load();
    } catch (err) {
      alert(err.response?.data?.detail || "Gagal approve");
    }
  };

  const handleDeletePO = async (id, permanent, status) => {
    const msg = permanent
      ? status === "approved"
        ? "Hapus permanen PO approved ini? Estimasi hutang dan transaksi otomatis yang belum dikonfirmasi akan ikut dihapus. PO dengan transaksi aktual, pembayaran, invoice, surat jalan, atau realisasi tidak dapat dihapus."
        : "Hapus permanen PO yang dibatalkan ini?"
      : "Batalkan PO ini?";
    if (!confirm(msg)) return;
    try {
      await poApi.delete(id, permanent);
      load();
    } catch (err) {
      alert(err.response?.data?.detail || "Gagal menghapus/membatalkan PO");
    }
  };

  // Search sudah dihandle di backend
  const filtered = pos;

  const handleExportRekapPDF = async () => {
    setExportingPdf(true);
    try {
      const params = {};
      if (filter.dapur_id) params.dapur_id = filter.dapur_id;
      if (filter.status) params.status = filter.status;
      if (filter.jenis_po) params.jenis_po = filter.jenis_po;
      if (filter.tanggal_po) {
        params.tanggal_dari = filter.tanggal_po;
        params.tanggal_sampai = filter.tanggal_po;
      }
      const res = await poApi.downloadRekapPDF(params);
      const blob = new Blob([res.data], { type: "application/pdf" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `Rekap_PO_${new Date().toISOString().slice(0, 10)}.pdf`;
      document.body.appendChild(a); a.click();
      document.body.removeChild(a); URL.revokeObjectURL(url);
    } catch {
      // fallback: print current page
      window.print();
    } finally {
      setExportingPdf(false);
    }
  };

  const handleSyncAll = async () => {
    if (!confirm("Sinkronkan harga jual semua PO dari Master Harga terbaru?")) return;
    setSyncingAll(true);
    try {
      await poApi.syncAllHarga();
      load();
    } catch (err) {
      alert(err.response?.data?.detail || "Gagal sinkronisasi");
    } finally {
      setSyncingAll(false);
    }
  };

  const handleDownloadMarketlist = async (e) => {
    e.preventDefault();
    if (mlForm.mode === "supplier_week" && !mlForm.supplier_id) {
      setMarketlistError("Pilih supplier untuk membuat rekap mingguan.");
      return;
    }
    setDownloading(true);
    setMarketlistError("");
    try {
      const params = { ...mlForm };
      if (!params.dapur_id) delete params.dapur_id;
      if (!params.supplier_id) delete params.supplier_id;
      const res = await poApi.downloadMarketlist(params);
      const blob = new Blob([res.data], { type: "application/pdf" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = mlForm.mode === "marketlist"
        ? `Marketlist_${mlForm.tanggal}.pdf`
        : `Rekap_PO_${mlForm.mode}_${mlForm.tanggal}.pdf`;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      URL.revokeObjectURL(url);
      setShowMarketlist(false);
    } catch (err) {
      setMarketlistError(err.response?.data?.detail || "Gagal membuat PDF rekap PO");
    } finally {
      setDownloading(false);
    }
  };

  const handlePrintSelected = async () => {
    if (selectedPos.length === 0) return;
    setPrintingBulk(true);
    try {
      const res = await poApi.downloadBulkPDF(selectedPos);
      const blob = new Blob([res.data], { type: "application/pdf" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `PO_Terpilih_${new Date().getTime()}.pdf`;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      URL.revokeObjectURL(url);
      setSelectedPos([]);
    } catch (err) {
      alert(err.response?.data?.detail || "Gagal mencetak PO");
    } finally {
      setPrintingBulk(false);
    }
  };

  const toggleSelectAll = () => {
    if (selectedPos.length === filtered.length) {
      setSelectedPos([]);
    } else {
      setSelectedPos(filtered.map(p => p.id));
    }
  };

  const toggleSelect = (id) => {
    setSelectedPos(prev => 
      prev.includes(id) ? prev.filter(i => i !== id) : [...prev, id]
    );
  };

  return (
    <div>
      <div className="page-header">
        <div>
          <h1 className="page-title">Daftar Purchase Order</h1>
          <p className="page-subtitle">
            {pagination.total} PO ditemukan
            {filter.tanggal_po
              ? ` · Tanggal ${formatDate(filter.tanggal_po)}`
              : " · Semua tanggal"}
          </p>
        </div>
        <div style={{ display: "flex", gap: 8 }}>
          {isAdmin && (
            <button className="btn btn-outline" onClick={handleSyncAll} disabled={syncingAll} title="Sinkronkan harga jual semua PO dari Master Harga">
              {syncingAll ? "🔄 Syncing..." : "🔄 Sync Master Harga"}
            </button>
          )}
          {selectedPos.length > 0 && (
            <button className="btn btn-primary" onClick={handlePrintSelected} disabled={printingBulk}>
              {printingBulk ? "⏳..." : `🖨 Print ${selectedPos.length} PO`}
            </button>
          )}
          <button className="btn btn-outline" style={{ color: "#7c3aed", borderColor: "#7c3aed" }} onClick={handleExportRekapPDF} disabled={exportingPdf}>
            {exportingPdf ? "⏳..." : "📄 Export Rekap"}
          </button>
          <button className="btn btn-outline" style={{ color: "#059669", borderColor: "#059669" }} onClick={() => { setMarketlistError(""); setShowMarketlist(true); }}>
            📄 Generate Rekap PO
          </button>
          {canViewHealth && (
            <Link href="/po/pemeriksaan" className="btn btn-outline">
              🔎 Pemeriksaan PO
            </Link>
          )}
          {user?.role !== "auditor" && (
            <>
              <Link href="/po/create" className="btn btn-outline">
                ➕ Buat PO Manual
              </Link>
              <Link href="/po/import" className="btn btn-primary">
                📥 Import PO dari Tabel
              </Link>
            </>
          )}
        </div>
      </div>

      {error && <div className="alert alert-error">{error}</div>}

      <div className="card">
        {/* Filter Bar */}
        <div className="filter-bar" style={{ flexWrap: "wrap", gap: 10 }}>
          <div className="search-box">
            <span className="search-box-icon">🔍</span>
            <input
              placeholder="Cari nomor PO atau dapur..."
              value={filter.search}
              onChange={e => setFilter({ ...filter, search: e.target.value })}
            />
          </div>
          <label className="form-group" style={{ margin: 0, minWidth: 170 }}>
            <span className="form-label" style={{ marginBottom: 4 }}>Tanggal PO</span>
            <input
              type="date"
              className="form-control"
              value={filter.tanggal_po}
              onChange={e => setFilter({ ...filter, tanggal_po: e.target.value })}
              aria-label="Filter tanggal PO"
            />
          </label>
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            onClick={() => setFilter({ ...filter, tanggal_po: getTodayDateInputValue() })}
          >
            Hari ini
          </button>
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            onClick={() => setFilter({ ...filter, tanggal_po: "" })}
          >
            Semua tanggal
          </button>
          {(!user || user.role !== 'operator') && (
            <select
              className="form-control"
              style={{ width: 180 }}
              value={filter.dapur_id}
              onChange={e => setFilter({ ...filter, dapur_id: e.target.value })}
            >
              <option value="">Semua Dapur</option>
              {dapur.map(d => <option key={d.id} value={d.id}>{d.nama}</option>)}
            </select>
          )}
          <select
            className="form-control"
            style={{ width: 160 }}
            value={filter.status}
            onChange={e => setFilter({ ...filter, status: e.target.value })}
          >
            <option value="">Semua Status</option>
            <option value="draft">Draft</option>
            <option value="approved">Approved</option>
            <option value="delivered">Delivered</option>
            <option value="invoiced">Invoiced</option>
            <option value="cancelled">Cancelled</option>
          </select>
          <select
            className="form-control"
            style={{ width: 160 }}
            value={filter.jenis_po}
            onChange={e => setFilter({ ...filter, jenis_po: e.target.value })}
          >
            <option value="">Semua Kategori</option>
            <option value="bahan_baku">📦 Bahan Baku</option>
            <option value="ops">⚙️ Operasional / OPS</option>
          </select>
        </div>
        <div style={{
          margin: "0 0 16px",
          padding: "10px 12px",
          borderRadius: 8,
          background: "#f8fafc",
          color: "var(--color-muted)",
          fontSize: 12,
        }}>
          Pemetaan supplier mengikuti dapur pada PO. Buka <strong>Supplier &amp; nota</strong> untuk memetakan item dan mencatat nota aktual per supplier.
        </div>

        {loading ? (
          <div className="loading-overlay"><div className="spinner" style={{ width: 32, height: 32 }}></div></div>
        ) : filtered.length === 0 ? (
          <div className="empty-state">
            <div className="empty-state-icon">📋</div>
            <div className="empty-state-title">
              {filter.tanggal_po ? "Belum ada PO pada tanggal ini" : "Tidak ada PO yang cocok"}
            </div>
            <div className="empty-state-sub">
              {filter.tanggal_po
                ? "Pilih tanggal lain atau tampilkan semua tanggal untuk melihat PO lainnya."
                : "Coba ubah filter atau buat PO baru."}
            </div>
          </div>
        ) : (
          <div className="table-wrapper">
            <table>
              <thead>
                <tr>
                  <th style={{ width: 40, textAlign: "center" }}>
                    <input 
                      type="checkbox" 
                      checked={selectedPos.length === filtered.length && filtered.length > 0}
                      onChange={toggleSelectAll}
                    />
                  </th>
                  <th>Nomor PO</th>
                  <th>Dapur</th>
                  <th>Kategori</th>
                  <th>Tanggal PO</th>
                  <th>Tanggal Kirim</th>
                  <th style={{ textAlign: "right" }}>Total Nilai</th>
                  <th>Status</th>
                  <th>Aksi</th>
                </tr>
              </thead>
              <tbody>
                {filtered.map(po => (
                  <tr key={po.id} className={selectedPos.includes(po.id) ? "selected-row" : ""}>
                    <td style={{ textAlign: "center" }}>
                      <input 
                        type="checkbox" 
                        checked={selectedPos.includes(po.id)}
                        onChange={() => toggleSelect(po.id)}
                      />
                    </td>
                    <td>
                      <Link href={`/po/${po.id}`} style={{ color: "var(--color-primary)", fontWeight: 600, textDecoration: "none" }}>
                        {po.nomor_po}
                      </Link>
                    </td>
                    <td>
                      <div style={{ fontWeight: 600 }}>{po.dapur?.nama}</div>
                      <div style={{ fontSize: 11, color: "var(--color-muted)" }}>{po.dapur?.kode}</div>
                    </td>
                    <td>
                      <span style={{
                        padding: "3px 8px", borderRadius: 6, fontSize: 11, fontWeight: 700,
                        background: po.jenis_po === "ops" ? "rgba(245,158,11,0.12)" : "rgba(99,102,241,0.12)",
                        color: po.jenis_po === "ops" ? "#d97706" : "#4f46e5"
                      }}>
                        {po.jenis_po === "ops" ? "⚙️ OPS" : "📦 Bahan Baku"}
                      </span>
                    </td>
                    <td>{formatDate(po.tanggal_po)}</td>
                    <td>{formatDate(po.tanggal_kirim) || "-"}</td>
                    <td style={{ textAlign: "right" }} className="rupiah">{formatRupiah(po.total_nilai)}</td>
                    <td><StatusBadge status={po.status} /></td>
                    <td>
                      <div style={{ display: "flex", gap: 6 }}>
                        {canManageSupplierReceipts ? (
                          <Link href={`/po/${po.id}#supplier-receipts`} className="btn btn-primary btn-sm">
                            🧾 Supplier &amp; nota
                          </Link>
                        ) : (
                          <Link href={`/po/${po.id}`} className="btn btn-ghost btn-sm">👁 Detail</Link>
                        )}
                        {po.status === "draft" && canApprove && (
                          <button className="btn btn-success btn-sm" onClick={() => handleApprove(po.id)} title="Approve PO">
                            ✓ Approve
                          </button>
                        )}
                        {po.status === "draft" && (!canInputPO || user?.role === "admin_koperasi") && user?.role !== "auditor" && (
                          <button className="btn btn-ghost btn-sm" style={{ color: "#dc2626" }} onClick={() => handleDeletePO(po.id, false, po.status)} title="Batalkan PO">
                            ✕ Batal
                          </button>
                        )}
                        {po.status === "cancelled" && ["super_admin", "admin", "admin_koperasi"].includes(user?.role) && (
                          <button className="btn btn-ghost btn-sm" style={{ color: "#dc2626" }} onClick={() => handleDeletePO(po.id, true, po.status)} title="Hapus Permanen dari Database">
                            🗑 Hapus
                          </button>
                        )}
                        {po.status === "approved" && ["super_admin", "admin", "admin_koperasi"].includes(user?.role) && (
                          <button className="btn btn-ghost btn-sm" style={{ color: "#dc2626" }} onClick={() => handleDeletePO(po.id, true, po.status)} title="Hapus PO Approved">
                            🗑 Hapus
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

        {/* Pagination Controls */}
        {pagination.total_pages > 1 && (
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", padding: "16px 20px", borderTop: "1px solid var(--color-border)" }}>
            <span style={{ fontSize: 13, color: "var(--color-muted)" }}>
              Halaman {pagination.page} dari {pagination.total_pages} · Total {pagination.total} PO
            </span>
            <div style={{ display: "flex", gap: 8 }}>
              <button
                className="btn btn-ghost btn-sm"
                disabled={currentPage <= 1 || loading}
                onClick={() => { const p = currentPage - 1; setCurrentPage(p); load(p); }}
              >
                ← Sebelumnya
              </button>
              <button
                className="btn btn-ghost btn-sm"
                disabled={currentPage >= pagination.total_pages || loading}
                onClick={() => { const p = currentPage + 1; setCurrentPage(p); load(p); }}
              >
                Berikutnya →
              </button>
            </div>
          </div>
        )}
      </div>

      {showMarketlist && (
        <div style={{ position: "fixed", inset: 0, background: "rgba(0,0,0,0.5)", zIndex: 1000, display: "flex", alignItems: "center", justifyContent: "center" }}>
          <div style={{ background: "white", padding: 24, borderRadius: 12, width: "min(460px, calc(100vw - 32px))", animation: "slideUp 0.2s ease" }}>
            <h2 style={{ fontSize: 18, fontWeight: 800, marginBottom: 16 }}>📄 Generate Rekap PO</h2>
            {marketlistError && <div className="alert alert-error">{marketlistError}</div>}
            <form onSubmit={handleDownloadMarketlist}>
              <div className="form-group">
                <label className="form-label">Jenis rekap</label>
                <select
                  className="form-control"
                  value={mlForm.mode}
                  onChange={e => setMlForm({ ...mlForm, mode: e.target.value, supplier_id: "" })}
                >
                  <option value="marketlist">Marketlist harian (gabungan item)</option>
                  <option value="supplier_day">Rekap harian semua supplier</option>
                  {canGenerateSupplierWeek && (
                    <option value="supplier_week">Rekap mingguan satu supplier</option>
                  )}
                </select>
              </div>
              <div className="form-group">
                <label className="form-label">
                  {mlForm.mode === "supplier_week" ? "Pilih tanggal dalam minggu PO" : "Tanggal PO"}
                </label>
                <input type="date" className="form-control" value={mlForm.tanggal} onChange={e => setMlForm({...mlForm, tanggal: e.target.value})} required />
                <div style={{ fontSize: 11, color: "var(--color-muted)", marginTop: 4 }}>
                  {mlForm.mode === "supplier_week"
                    ? "Rekap mencakup Minggu sampai Sabtu dan hanya supplier terpilih."
                    : mlForm.mode === "supplier_day"
                      ? "Semua supplier pada tanggal ini dikelompokkan per dapur dan item."
                      : "Item yang sama dari dapur berbeda akan otomatis digabung."}
                </div>
              </div>
              {mlForm.mode === "supplier_week" && (
                <div className="form-group" style={{ marginTop: 12 }}>
                  <label className="form-label">Supplier</label>
                  <select
                    className="form-control"
                    value={mlForm.supplier_id}
                    onChange={e => setMlForm({ ...mlForm, supplier_id: e.target.value })}
                    required
                    disabled={!supplierListLoaded}
                  >
                    <option value="">
                      {supplierListLoaded ? "Pilih supplier..." : "Memuat supplier..."}
                    </option>
                    {supplierList.map(supplier => (
                      <option key={supplier.id} value={supplier.id}>{supplier.nama}</option>
                    ))}
                  </select>
                  {supplierLoadError && (
                    <div className="alert alert-error" style={{ marginTop: 8 }}>
                      {supplierLoadError}
                    </div>
                  )}
                </div>
              )}
              <div className="form-group" style={{ marginTop: 12 }}>
                <label className="form-label">Filter Dapur (Opsional)</label>
                <select className="form-control" value={mlForm.dapur_id} onChange={e => setMlForm({...mlForm, dapur_id: e.target.value})}>
                  <option value="">Semua Dapur (Digabung)</option>
                  {dapur.map(d => <option key={d.id} value={d.id}>{d.nama}</option>)}
                </select>
                <div style={{ fontSize: 11, color: "var(--color-muted)", marginTop: 4 }}>
                  Kosongkan untuk mencakup semua dapur. PO draft tetap ikut direkap.
                </div>
              </div>
              <div style={{ display: "flex", gap: 8, marginTop: 24, justifyContent: "flex-end" }}>
                <button type="button" className="btn btn-ghost" onClick={() => setShowMarketlist(false)}>Batal</button>
                <button type="submit" className="btn btn-primary" disabled={downloading}>
                  {downloading ? "⏳ Loading..." : "📥 Download PDF"}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      <style>{`
        @keyframes slideUp { from { transform: translateY(20px); opacity: 0; } to { transform: none; opacity: 1; } }
      `}</style>
    </div>
  );
}

POPage.title = "Purchase Order";
POPage.subtitle = "Kelola semua PO masuk dari dapur";
