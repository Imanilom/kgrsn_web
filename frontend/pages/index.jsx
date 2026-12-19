import { useEffect, useState } from "react";
import Link from "next/link";
import { dashboardApi, dapurApi } from "@/lib/api";
import { formatRupiah } from "@/components/Layout";
import { useCurrentUser } from "@/lib/useCurrentUser";
import {
  LineChart, Line, BarChart, Bar, XAxis, YAxis, CartesianGrid, Tooltip,
  ResponsiveContainer, Legend,
} from "recharts";

const receiptRoles = ["super_admin", "admin", "admin_koperasi", "finance", "akuntan", "operator", "auditor"];
const receiptManagementRoles = ["super_admin", "admin", "admin_koperasi", "finance", "akuntan"];

export default function Dashboard() {
  const user = useCurrentUser();
  const userRole = user?.role;
  const userDapurId = user?.dapur_id;
  const now = new Date();
  const [startDate, setStartDate] = useState(`${now.getFullYear()}-01-01`);
  const [endDate, setEndDate] = useState(now.toISOString().slice(0, 10));
  const [selectedDapurIds, setSelectedDapurIds] = useState([]);
  const [groupBy, setGroupBy] = useState("gabungan");
  const [customGroupText, setCustomGroupText] = useState("");
  const [dapurs, setDapurs] = useState([]);
  const [financialData, setFinancialData] = useState(null);
  const [financialError, setFinancialError] = useState("");
  const [pendingReceipts, setPendingReceipts] = useState([]);
  const [pendingReceiptError, setPendingReceiptError] = useState("");
  const [pendingReceiptsLoaded, setPendingReceiptsLoaded] = useState(false);
  const [pendingReceiptSearch, setPendingReceiptSearch] = useState("");
  const [pendingReceiptStatus, setPendingReceiptStatus] = useState("");
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let active = true;
    dapurApi.list()
      .then(result => { if (active) setDapurs(result.data); })
      .catch(error => { if (active) setFinancialError(error.response?.data?.detail || "Gagal memuat daftar dapur."); });
    return () => { active = false; };
  }, []);

  useEffect(() => {
    if (userRole && ["akuntan", "operator"].includes(userRole) && userDapurId) {
      Promise.resolve().then(() => setSelectedDapurIds([String(userDapurId)]));
    }
  }, [userRole, userDapurId]);

  useEffect(() => {
    const controller = new AbortController();
    let active = true;
    const customGroups = customGroupText.split(";").map((group, index) => {
      const ids = group.split(",").map(value => Number(value.trim())).filter(Number.isInteger);
      return ids.length ? { label: `Kelompok ${index + 1}`, dapur_ids: ids } : null;
    }).filter(Boolean);
    dashboardApi.financialSummary({
      start_date: startDate,
      end_date: endDate,
      dapur_ids: selectedDapurIds.join(","),
      group_by: groupBy,
      ...(groupBy === "kustom" ? { custom_groups: JSON.stringify(customGroups) } : {}),
    }, { signal: controller.signal })
      .then(result => { if (active) { setFinancialData(result.data); setFinancialError(""); } })
      .catch(error => {
        if (active && error.name !== "CanceledError" && error.code !== "ERR_CANCELED") {
          setFinancialError(error.response?.data?.detail || "Gagal memuat ringkasan keuangan.");
        }
      })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; controller.abort(); };
  }, [startDate, endDate, selectedDapurIds, groupBy, customGroupText]);

  useEffect(() => {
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

  if (loading && !financialData) return (
    <div className="loading-overlay">
      <div style={{ textAlign: "center" }}>
        <div className="spinner" style={{ width: 40, height: 40, borderWidth: 4 }}></div>
        <p style={{ marginTop: 12, color: "var(--color-muted)" }}>Memuat dashboard...</p>
      </div>
    </div>
  );

  const kpi = financialData?.kpi;
  const stats = kpi ? [
    { label: "Pendapatan", value: formatRupiah(kpi.pendapatan), source: "Invoice paid + unpaid non-cancelled", icon: "💰" },
    { label: "Modal", value: formatRupiah(kpi.modal), source: "Invoice bahan baku · qty × harga beli", icon: "🛒" },
    { label: "Laba kotor", value: formatRupiah(kpi.laba_kotor), source: "Pendapatan − modal", icon: "📈" },
    { label: "Hutang berjalan", value: formatRupiah(kpi.hutang_berjalan), source: "Sisa hutang supplier saat ini", icon: "🧾" },
    { label: "Nota tertunda", value: `${kpi.nota_tertunda.jumlah} · ${formatRupiah(kpi.nota_tertunda.total)}`, source: "Estimasi PO belum dikonfirmasi", icon: "⏳" },
    { label: "Transfer belum jadi nota", value: `${kpi.transfer_belum_jadi_nota.jumlah} · ${formatRupiah(kpi.transfer_belum_jadi_nota.total)}`, source: "Debit pembelian tanpa BLJ aktual", icon: "🏦" },
    { label: "Selisih invoice vs belanja", value: formatRupiah(kpi.selisih_belanja_invoice), source: "Modal invoice − BLJ aktual", icon: "⚖️" },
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
          <h1 className="page-title">Dashboard Keuangan</h1>
          <p className="page-subtitle">Angka memakai definisi laporan keuangan yang sama</p>
        </div>
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
          <select
            multiple
            aria-label="Filter dapur dashboard"
            value={selectedDapurIds}
            disabled={["akuntan", "operator"].includes(userRole)}
            onChange={event => setSelectedDapurIds(Array.from(event.target.selectedOptions, option => option.value))}
            style={{ minHeight: 40 }}
          >
            {dapurs.map(kitchen => <option key={kitchen.id} value={String(kitchen.id)}>{kitchen.nama}</option>)}
          </select>
          <select aria-label="Mode pengelompokan dashboard" value={groupBy} onChange={event => setGroupBy(event.target.value)}>
            <option value="dapur">Per dapur</option>
            <option value="gabungan">Gabungan</option>
            <option value="kustom">Kelompok kustom</option>
          </select>
          {groupBy === "kustom" && (
            <input
              aria-label="Kelompok dapur dashboard"
              placeholder="Contoh ID: 1,2;3"
              value={customGroupText}
              onChange={event => setCustomGroupText(event.target.value)}
            />
          )}
          <input type="date" value={startDate} onChange={event => setStartDate(event.target.value)} />
          <input type="date" value={endDate} onChange={event => setEndDate(event.target.value)} />
        </div>
      </div>

      {financialError && <div className="alert alert-error" style={{ marginBottom: 16 }}>{financialError}</div>}
      {/* Stat Cards */}
      <div className="stat-grid">
        {stats.map((s, i) => (
          <div key={i} className="stat-card">
            <div className="stat-icon primary">{s.icon}</div>
            <div>
              <div className="stat-value">{s.value}</div>
              <div className="stat-label">{s.label}</div>
              <div style={{ fontSize: 10, color: "var(--color-muted)", marginTop: 4 }}>{s.source}</div>
              <div style={{ fontSize: 9, color: "var(--color-muted)" }}>Diperbarui {financialData?.generated_at}</div>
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
      <div className="card" style={{ marginBottom: 24 }}>
        <div className="card-header">
          <div className="card-title">📈 Tren bulanan pendapatan, modal, dan laba kotor</div>
          <div style={{ fontSize: 11, color: "var(--color-muted)" }}>Sumber: laporan keuangan · diperbarui {financialData?.generated_at}</div>
        </div>
        {financialData?.groups?.length > 1 && (
          <div className="card" style={{ marginBottom: 24 }}>
            <div className="card-header">
              <div className="card-title">Perbandingan kelompok dapur · {financialData.group_by}</div>
              <div style={{ fontSize: 11, color: "var(--color-muted)" }}>Sumber: laporan keuangan · diperbarui {financialData.generated_at}</div>
            </div>
            <ResponsiveContainer width="100%" height={280}>
              <BarChart data={financialData.groups}>
                <CartesianGrid strokeDasharray="3 3" stroke="#f1f5f9" />
                <XAxis dataKey="label" tick={{ fontSize: 11 }} />
                <YAxis tick={{ fontSize: 11 }} tickFormatter={value => `${Math.round(value / 1000000)}jt`} />
                <Tooltip formatter={value => formatRupiah(value)} />
                <Legend />
                <Bar dataKey="pendapatan" fill="#10b981" name="Pendapatan" />
                <Bar dataKey="modal" fill="#ef4444" name="Modal" />
                <Bar dataKey="laba_kotor" fill="#6366f1" name="Laba kotor" />
              </BarChart>
            </ResponsiveContainer>
          </div>
        )}
        {financialData?.trend?.length ? (
          <ResponsiveContainer width="100%" height={280}>
            <LineChart data={financialData.trend} margin={{ top: 8, right: 16, left: 8, bottom: 8 }}>
              <CartesianGrid strokeDasharray="3 3" stroke="#f1f5f9" />
              <XAxis dataKey="periode" tick={{ fontSize: 11 }} />
              <YAxis tick={{ fontSize: 11 }} tickFormatter={value => `${Math.round(value / 1000000)}jt`} />
              <Tooltip formatter={value => formatRupiah(value)} />
              <Legend />
              <Line type="monotone" dataKey="pendapatan" stroke="#10b981" strokeWidth={2} name="Pendapatan" />
              <Line type="monotone" dataKey="modal" stroke="#ef4444" strokeWidth={2} name="Modal" />
              <Line type="monotone" dataKey="laba_kotor" stroke="#6366f1" strokeWidth={2} name="Laba kotor" />
            </LineChart>
          </ResponsiveContainer>
        ) : <div className="empty-state">Tidak ada data pada rentang yang dipilih.</div>}
      </div>
    </div>
  );
}

Dashboard.title = "Dashboard";
Dashboard.subtitle = "Ringkasan sistem PO";
