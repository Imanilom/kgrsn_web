import { useEffect, useState } from "react";
import { poApi, dapurApi } from "@/lib/api";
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
  const [mlForm, setMlForm] = useState({ tanggal: new Date().toISOString().slice(0, 10), dapur_id: "" });
  const [downloading, setDownloading] = useState(false);
  const [exportingPdf, setExportingPdf] = useState(false);
  const [printingBulk, setPrintingBulk] = useState(false);
  const [selectedPos, setSelectedPos] = useState([]);
  const [pagination, setPagination] = useState({ page: 1, total: 0, total_pages: 1, size: 50 });
  const [currentPage, setCurrentPage] = useState(1);
  const [healthOverview, setHealthOverview] = useState(null);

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
      if (canViewHealth) {
        poApi.healthOverview()
          .then(r => setHealthOverview(r.data))
          .catch(err => setError(err.response?.data?.detail || "Gagal memuat ringkasan kesehatan PO"));
      }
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
    setDownloading(true);
    try {
      const params = { ...mlForm };
      if (!params.dapur_id) delete params.dapur_id;
      const res = await poApi.downloadMarketlist(params);
      const blob = new Blob([res.data], { type: "application/pdf" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `Marketlist_${mlForm.tanggal}.pdf`;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      URL.revokeObjectURL(url);
      setShowMarketlist(false);
    } catch (err) {
      alert("Gagal download PDF Marketlist (Pastikan ada PO di tanggal tersebut)");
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
          <button className="btn btn-outline" style={{ color: "#059669", borderColor: "#059669" }} onClick={() => setShowMarketlist(true)}>
            📄 Print Marketlist
          </button>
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

      {canViewHealth && healthOverview && (
        <section className="card" style={{ marginBottom: 16 }}>
          <div className="card-title" style={{ marginBottom: 12 }}>🔎 Ringkasan Kesehatan PO & Pembelian</div>
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(160px, 1fr))", gap: 10, marginBottom: 14 }}>
            {[
              ["PO aktif", healthOverview.summary.jumlah_po_aktif],
              ["PO tanpa invoice aktif", healthOverview.summary.po_perlu_invoice],
              ["Baris PO belum dibeli", healthOverview.summary.baris_po_belum_dibelanjakan],
              ["Belanja belum terpetakan", healthOverview.summary.baris_transaksi_perlu_pemetaan],
              ["Alokasi belanja berlebih", healthOverview.summary.baris_transaksi_alokasi_berlebih],
              ["Invoice total tidak cocok", healthOverview.summary.invoice_total_tidak_cocok],
            ].map(([label, count]) => (
              <div key={label} style={{ padding: 10, borderRadius: 8, background: count > 0 && label !== "PO aktif" ? "#fffbeb" : "#f8fafc" }}>
                <div style={{ fontSize: 11, color: "var(--color-muted)" }}>{label}</div>
                <div style={{ fontSize: 20, fontWeight: 800 }}>{count}</div>
              </div>
            ))}
          </div>
          {(healthOverview.po_perlu_invoice.length > 0 || healthOverview.invoice_total_tidak_cocok.length > 0) && (
            <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(260px, 1fr))", gap: 12, marginBottom: 14 }}>
              {healthOverview.po_perlu_invoice.length > 0 && (
                <div style={{ padding: 10, background: "#fffbeb", borderRadius: 8 }}>
                  <strong style={{ fontSize: 12 }}>PO tanpa invoice aktif</strong>
                  {healthOverview.po_perlu_invoice.slice(0, 5).map(po => (
                    <div key={po.id} style={{ marginTop: 6, fontSize: 12 }}>
                      <Link href={`/po/${po.id}`}>{po.nomor_po}</Link> · {po.status} · {po.dapur}
                    </div>
                  ))}
                </div>
              )}
              {healthOverview.invoice_total_tidak_cocok.length > 0 && (
                <div style={{ padding: 10, background: "#fef2f2", borderRadius: 8 }}>
                  <strong style={{ fontSize: 12 }}>Invoice dengan total detail berbeda</strong>
                  {healthOverview.invoice_total_tidak_cocok.slice(0, 5).map(invoice => (
                    <div key={invoice.invoice_id} style={{ marginTop: 6, fontSize: 12 }}>
                      <Link href={`/invoice/${invoice.invoice_id}`}>{invoice.nomor_invoice}</Link>
                      {" · "}Header {formatRupiah(invoice.total)} / detail {formatRupiah(invoice.total_detail)}
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
          {healthOverview.transaksi_perlu_pemetaan.length > 0 ? (
            <div className="table-wrapper">
              <table>
                <thead><tr><th>Transaksi</th><th>Item</th><th>Qty belum terpetakan</th><th>PO terhubung</th><th>Aksi</th></tr></thead>
                <tbody>
                  {healthOverview.transaksi_perlu_pemetaan.slice(0, 10).map(gap => (
                    <tr key={gap.detail_id}>
                      <td>{isAdmin ? <Link href={`/belanja/${gap.transaksi_id}`}>{gap.nomor_transaksi}</Link> : gap.nomor_transaksi}<div style={{ fontSize: 11, color: "var(--color-muted)" }}>{formatDate(gap.tanggal_belanja)}</div></td>
                      <td>{gap.nama_item}</td>
                      <td style={{ color: gap.status === "alokasi_berlebih" ? "#b91c1c" : "#b45309" }}>
                        {gap.status === "alokasi_berlebih" ? `Lebih ${Math.abs(gap.qty_belum_terpetakan)}` : gap.qty_belum_terpetakan}
                      </td>
                      <td>{gap.po_terkait.map(po => po.nomor_po).filter(Boolean).join(", ") || "—"}</td>
                      <td>{isAdmin ? <Link className="btn btn-ghost btn-sm" href={`/belanja/edit/${gap.transaksi_id}`}>Perbaiki</Link> : "Perlu ditangani admin"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {healthOverview.jumlah_transaksi_perlu_pemetaan > 10 && (
                <div style={{ padding: "8px 12px", fontSize: 12, color: "var(--color-muted)" }}>
                  Menampilkan 10 dari {healthOverview.jumlah_transaksi_perlu_pemetaan} baris yang perlu diperiksa.
                </div>
              )}
            </div>
          ) : (
            <div style={{ color: "#166534", fontSize: 13 }}>✓ Semua baris belanja sudah dialokasikan penuh ke PO.</div>
          )}
        </section>
      )}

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
          <div style={{ background: "white", padding: 24, borderRadius: 12, width: 400, animation: "slideUp 0.2s ease" }}>
            <h2 style={{ fontSize: 18, fontWeight: 800, marginBottom: 16 }}>📄 Print Marketlist</h2>
            <form onSubmit={handleDownloadMarketlist}>
              <div className="form-group">
                <label className="form-label">Tanggal PO (Belanja)</label>
                <input type="date" className="form-control" value={mlForm.tanggal} onChange={e => setMlForm({...mlForm, tanggal: e.target.value})} required />
              </div>
              <div className="form-group" style={{ marginTop: 12 }}>
                <label className="form-label">Filter Dapur (Opsional)</label>
                <select className="form-control" value={mlForm.dapur_id} onChange={e => setMlForm({...mlForm, dapur_id: e.target.value})}>
                  <option value="">Semua Dapur (Digabung)</option>
                  {dapur.map(d => <option key={d.id} value={d.id}>{d.nama}</option>)}
                </select>
                <div style={{ fontSize: 11, color: "var(--color-muted)", marginTop: 4 }}>
                  Item yang sama dari dapur berbeda akan otomatis digabung. Termasuk PO yang masih Draft.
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
