import { useEffect, useState } from "react";
import Link from "next/link";
import { dashboardApi } from "@/lib/api";
import { formatRupiah } from "@/components/Layout";
import { useCurrentUser } from "@/lib/useCurrentUser";
import {
  BarChart, Bar, XAxis, YAxis, CartesianGrid, Tooltip,
  ResponsiveContainer, PieChart, Pie, Cell, Legend,
} from "recharts";

const COLORS = ["#6366f1", "#10b981", "#f59e0b", "#ef4444", "#3b82f6", "#8b5cf6"];
const receiptRoles = ["super_admin", "admin", "admin_koperasi", "finance", "akuntan", "operator", "auditor"];
const receiptManagementRoles = ["super_admin", "admin", "admin_koperasi", "finance", "akuntan"];

export default function Dashboard() {
  const user = useCurrentUser();
  const userRole = user?.role;
  const userDapurId = user?.dapur_id;
  const [summary, setSummary] = useState(null);
  const [trend, setTrend] = useState([]);
  const [perDapur, setPerDapur] = useState([]);
  const [pendingReceipts, setPendingReceipts] = useState([]);
  const [pendingReceiptError, setPendingReceiptError] = useState("");
  const [pendingReceiptsLoaded, setPendingReceiptsLoaded] = useState(false);
  const [pendingReceiptSearch, setPendingReceiptSearch] = useState("");
  const [pendingReceiptStatus, setPendingReceiptStatus] = useState("");
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    Promise.all([
      dashboardApi.summary(),
      dashboardApi.monthlyTrend(),
      dashboardApi.poPerDapur(),
    ]).then(([s, t, d]) => {
      setSummary(s.data);
      setTrend(t.data);
      setPerDapur(d.data);
    }).catch(console.error)
      .finally(() => setLoading(false));
    if (!userRole || !receiptRoles.includes(userRole)) return;
    dashboardApi.pendingReceipts()
      .then(result => {
        setPendingReceipts(result.data.data || []);
        setPendingReceiptsLoaded(true);
      })
      .catch(error => {
        setPendingReceiptError(error.response?.data?.detail || "Gagal memuat daftar nota supplier yang belum masuk.");
        setPendingReceiptsLoaded(true);
      });
  }, [userRole, userDapurId]);

  if (loading) return (
    <div className="loading-overlay">
      <div style={{ textAlign: "center" }}>
        <div className="spinner" style={{ width: 40, height: 40, borderWidth: 4 }}></div>
        <p style={{ marginTop: 12, color: "var(--color-muted)" }}>Memuat dashboard...</p>
      </div>
    </div>
  );

  const stats = summary ? [
    { label: "Total PO", value: summary.total_po, icon: "📋", color: "primary" },
    { label: "PO Menunggu Approval", value: summary.po_draft, icon: "⏳", color: "warning" },
    { label: "Invoice Belum Lunas", value: summary.invoice_unpaid, icon: "💸", color: "danger" },
    { label: "Total Nilai Invoice", value: formatRupiah(summary.total_invoice_value), icon: "💰", color: "success" },
    { label: "Total Nilai PO (Beli)", value: formatRupiah(summary.total_po_value), icon: "📦", color: "info" },
    { label: "Jumlah Dapur Aktif", value: summary.total_dapur, icon: "🍳", color: "primary" },
  ] : [];
  const pendingReceiptRows = pendingReceipts.flatMap(po =>
    (po.suppliers || []).map(supplier => ({ ...supplier, ...po, key: `${po.po_id}-${supplier.supplier_id}` }))
  );
  const searchTerm = pendingReceiptSearch.trim().toLowerCase();
  const visiblePendingReceiptRows = pendingReceiptRows.filter(row => {
    if (pendingReceiptStatus && row.receipt_status !== pendingReceiptStatus) return false;
    if (!searchTerm) return true;
    return [
      row.nomor_po,
      row.dapur,
      row.supplier_nama,
      ...(row.details || []).map(detail => detail.nama_item),
    ].filter(Boolean).some(value => String(value).toLowerCase().includes(searchTerm));
  });
  const canOpenPurchaseTransactions = ["admin", "super_admin"].includes(userRole);
  const canManageSupplierReceipts = receiptManagementRoles.includes(userRole);

  return (
    <div>
      <div className="page-header">
        <div>
          <h1 className="page-title">Dashboard</h1>
          <p className="page-subtitle">Ringkasan aktivitas Purchase Order</p>
        </div>
      </div>

      {/* Stat Cards */}
      <div className="stat-grid">
        {stats.map((s, i) => (
          <div key={i} className="stat-card">
            <div className={`stat-icon ${s.color}`}>{s.icon}</div>
            <div>
              <div className="stat-value">{s.value}</div>
              <div className="stat-label">{s.label}</div>
            </div>
          </div>
        ))}
      </div>

      {pendingReceiptError && (
        <div className="alert alert-error" style={{ marginBottom: 16 }}>{pendingReceiptError}</div>
      )}
      {userRole && receiptRoles.includes(userRole) && pendingReceiptsLoaded
        && !pendingReceiptError && pendingReceiptRows.length === 0 && (
        <div className="alert alert-success" style={{ marginBottom: 16 }}>
          ✓ Tidak ada nota supplier tertunda. Semua nota pada PO yang disetujui sudah dikonfirmasi.
        </div>
      )}
      {pendingReceiptRows.length > 0 && (
        <section id="pending-receipt-queue" className="card" style={{ marginBottom: 24 }}>
          <div className="card-header" style={{ display: "flex", flexWrap: "wrap", justifyContent: "space-between", gap: 10 }}>
            <div>
              <div className="card-title">🧾 Antrean pencocokan nota ({pendingReceiptRows.length} supplier)</div>
              <div style={{ color: "var(--color-muted)", fontSize: 12, marginTop: 4 }}>
                Antrean untuk PO yang sudah disetujui. Buka PO untuk input nota, atau transaksi belanja untuk membandingkan estimasinya.
              </div>
            </div>
            <div style={{ display: "flex", gap: 8, minWidth: 280 }}>
              <input
                className="form-control"
                placeholder="Cari PO, dapur, supplier, item..."
                value={pendingReceiptSearch}
                onChange={event => setPendingReceiptSearch(event.target.value)}
              />
              <select
                className="form-control"
                style={{ maxWidth: 170 }}
                aria-label="Filter status nota"
                value={pendingReceiptStatus}
                onChange={event => setPendingReceiptStatus(event.target.value)}
              >
                <option value="">Semua status</option>
                <option value="pending">Belum diinput</option>
                <option value="partial">Sudah sebagian</option>
              </select>
            </div>
          </div>
          <div className="table-wrapper">
            <table>
              <thead>
                <tr>
                  <th>PO / Tanggal</th>
                  <th>Dapur</th>
                  <th>Supplier</th>
                  <th>Item dan qty tersisa</th>
                  <th>Status nota</th>
                  <th>Umur</th>
                  <th style={{ textAlign: "right" }}>Estimasi sisa</th>
                  <th>Aksi</th>
                </tr>
              </thead>
              <tbody>
                {visiblePendingReceiptRows.map(item => {
                  const remainingItems = (item.details || []).filter(detail => Number(detail.qty_sisa) > 0);
                  return (
                  <tr key={item.key}>
                    <td><strong>{item.nomor_po}</strong><div style={{ color: "var(--color-muted)", fontSize: 11 }}>{item.tanggal_po}</div></td>
                    <td>{item.dapur || "—"}</td>
                    <td>{item.supplier_nama || "—"}</td>
                    <td style={{ minWidth: 180 }}>
                      {remainingItems.length ? remainingItems.slice(0, 4).map(detail => (
                        <div key={detail.po_detail_id} style={{ fontSize: 12 }}>
                          {detail.nama_item}: <strong>{detail.qty_sisa} {detail.satuan || ""}</strong>
                        </div>
                      )) : <span style={{ color: "var(--color-muted)" }}>Tidak ada rincian sisa</span>}
                      {remainingItems.length > 4 && <div style={{ fontSize: 11, color: "var(--color-muted)" }}>+{remainingItems.length - 4} item lainnya</div>}
                    </td>
                    <td>
                      <span style={{
                        padding: "3px 8px",
                        borderRadius: 99,
                        fontSize: 11,
                        fontWeight: 700,
                        background: item.receipt_status === "partial" ? "#fffbeb" : "#fef2f2",
                        color: item.receipt_status === "partial" ? "#b45309" : "#b91c1c",
                      }}>
                        {item.receipt_status === "partial" ? "Sudah sebagian" : "Belum diinput"}
                      </span>
                      {item.nomor_nota && <div style={{ fontSize: 11, color: "var(--color-muted)", marginTop: 3 }}>{item.nomor_nota}</div>}
                    </td>
                    <td>{item.umur_hari} hari</td>
                    <td style={{ textAlign: "right" }} className="rupiah">{formatRupiah(item.estimasi_sisa)}</td>
                    <td>
                      <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
                        <Link className="btn btn-primary btn-sm" href={`/po/${item.po_id}#supplier-receipts`}>
                          {canManageSupplierReceipts
                            ? item.receipt_status === "partial" ? "Lanjut nota" : "Input nota"
                            : "Buka PO"}
                        </Link>
                        {canOpenPurchaseTransactions && item.transaksi_id && (
                          <Link className="btn btn-ghost btn-sm" href={`/belanja/${item.transaksi_id}`}>
                            Transaksi belanja
                          </Link>
                        )}
                      </div>
                    </td>
                  </tr>
                  );
                })}
                {visiblePendingReceiptRows.length === 0 && (
                  <tr><td colSpan={8} style={{ textAlign: "center", color: "var(--color-muted)", padding: 20 }}>Tidak ada nota yang cocok dengan pencarian/filter ini.</td></tr>
                )}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {/* Charts */}
      <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 20, marginBottom: 24 }}>
        {/* Monthly Trend */}
        <div className="card">
          <div className="card-header">
            <div className="card-title">📈 Trend PO per Bulan</div>
          </div>
          <ResponsiveContainer width="100%" height={240}>
            <BarChart data={trend} margin={{ top: 5, right: 5, left: 5, bottom: 5 }}>
              <CartesianGrid strokeDasharray="3 3" stroke="#f1f5f9" />
              <XAxis dataKey="bulan" tick={{ fontSize: 11 }} />
              <YAxis tick={{ fontSize: 11 }} />
              <Tooltip
                formatter={(val, name) => [
                  name === "total_nilai" ? formatRupiah(val) : val,
                  name === "total_nilai" ? "Nilai" : "Jumlah PO"
                ]}
              />
              <Bar dataKey="total_po" fill="#6366f1" radius={[4, 4, 0, 0]} name="total_po" />
            </BarChart>
          </ResponsiveContainer>
        </div>

        {/* PO per Dapur */}
        <div className="card">
          <div className="card-header">
            <div className="card-title">🍳 PO per Dapur</div>
          </div>
          {perDapur.length > 0 ? (
            <ResponsiveContainer width="100%" height={240}>
              <PieChart>
                <Pie
                  data={perDapur}
                  dataKey="total_po"
                  nameKey="nama"
                  cx="50%" cy="50%"
                  innerRadius={60}
                  outerRadius={90}
                  paddingAngle={3}
                >
                  {perDapur.map((_, i) => (
                    <Cell key={i} fill={COLORS[i % COLORS.length]} />
                  ))}
                </Pie>
                <Tooltip formatter={(val) => [`${val} PO`, "Jumlah"]} />
                <Legend iconType="circle" iconSize={10} />
              </PieChart>
            </ResponsiveContainer>
          ) : (
            <div className="empty-state">
              <div className="empty-state-icon">📊</div>
              <div className="empty-state-title">Belum ada data</div>
            </div>
          )}
        </div>
      </div>

      {/* Per Dapur Table */}
      {perDapur.length > 0 && (
        <div className="card">
          <div className="card-header">
            <div className="card-title">📊 Rekapitulasi per Dapur</div>
          </div>
          <div className="table-wrapper">
            <table>
              <thead>
                <tr>
                  <th>Dapur</th>
                  <th style={{ textAlign: "right" }}>Total PO</th>
                  <th style={{ textAlign: "right" }}>Total Nilai PO</th>
                </tr>
              </thead>
              <tbody>
                {perDapur.map((d, i) => (
                  <tr key={i}>
                    <td><strong>{d.nama}</strong></td>
                    <td style={{ textAlign: "right" }}>{d.total_po}</td>
                    <td style={{ textAlign: "right" }} className="rupiah">{formatRupiah(d.total_nilai)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
}

Dashboard.title = "Dashboard";
Dashboard.subtitle = "Ringkasan sistem PO";
