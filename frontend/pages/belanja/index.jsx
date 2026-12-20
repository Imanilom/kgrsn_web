import { useState, useEffect, useCallback, useMemo } from "react";
import Link from "next/link";
import { useRouter } from "next/router";
import { belanjaApi, dapurApi, supplierApi } from "@/lib/api";
import { formatRupiah } from "@/components/Layout";
import { useCurrentUser } from "@/lib/useCurrentUser";

const STATUS_COLOR = {
  draft: { bg: "#f1f5f9", text: "#475569", label: "📝 Draft" },
  lunas: { bg: "rgba(16,185,129,0.1)", text: "#059669", label: "✅ Lunas" },
  sebagian: { bg: "rgba(245,158,11,0.1)", text: "#b45309", label: "⏳ Sebagian" },
};

function formatDate(d) {
  if (!d) return "—";
  return new Date(d + "T00:00").toLocaleDateString("id-ID", { day: "2-digit", month: "short", year: "numeric" });
}

function currentMonthValue() {
  const now = new Date();
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}`;
}

function monthDateRange(month) {
  const [year, monthNumber] = month.split("-").map(Number);
  const lastDay = new Date(year, monthNumber, 0).getDate();
  return {
    tanggal_mulai: `${month}-01`,
    tanggal_selesai: `${month}-${String(lastDay).padStart(2, "0")}`,
  };
}

function currentMonthDateRange() {
  return monthDateRange(currentMonthValue());
}

export default function BelanjaIndex() {
  const router = useRouter();
  const user = useCurrentUser();
  const [list, setList] = useState([]);
  const [summary, setSummary] = useState({
    jumlah_transaksi: 0,
    total_nilai: 0,
    total_nilai_aktual: 0,
    total_estimasi: 0,
    total_sisa_hutang: 0,
  });
  const [total, setTotal] = useState(0);
  const [totalPages, setTotalPages] = useState(0);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [sortBy, setSortBy] = useState("tanggal_belanja");
  const [sortOrder, setSortOrder] = useState("desc");
  const [dapurOptions, setDapurOptions] = useState([]);
  const [supplierOptions, setSupplierOptions] = useState([]);
  const [detailsById, setDetailsById] = useState({});
  const [loadingDetails, setLoadingDetails] = useState({});
  const [refreshKey, setRefreshKey] = useState(0);
  const [urlReady, setUrlReady] = useState(false);
  const [loading, setLoading] = useState(true);
  const [filter, setFilter] = useState(() => ({
    dapur_id: "",
    supplier_id: "",
    status: "",
    jenis: "",
    po_search: "",
    search: "",
    ...currentMonthDateRange(),
  }));
  const [searchInput, setSearchInput] = useState("");
  const [syncingPoHutang, setSyncingPoHutang] = useState(false);
  const [selected, setSelected] = useState([]); // for konsolidasi
  const [showKonsolidasi, setShowKonsolidasi] = useState(false);
  const defaultJatuhTempoStr = (() => { const d = new Date(); d.setDate(d.getDate() + 3); return d.toISOString().slice(0, 10); })();
  const [konsolidasiForm, setKonsolidasiForm] = useState({ jatuh_tempo: defaultJatuhTempoStr, catatan: "" });
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [success, setSuccess] = useState("");
  const [expanded, setExpanded] = useState({});
  const load = useCallback(() => {
    setLoading(true);
    setRefreshKey(value => value + 1);
  }, []);
  const updateFilter = (key, value) => {
    setSelected([]);
    setLoading(true);
    setPage(1);
    setFilter(current => ({ ...current, [key]: value }));
  };

  useEffect(() => {
    let active = true;
    Promise.all([dapurApi.list(), supplierApi.list({ is_active: true })])
      .then(([dapursResponse, suppliersResponse]) => {
        if (!active) return;
        setDapurOptions(dapursResponse.data);
        setSupplierOptions(suppliersResponse.data);
      })
      .catch(error => {
        if (active) setError(error.response?.data?.detail || "Gagal memuat pilihan dapur dan supplier.");
      });
    return () => { active = false; };
  }, []);

  useEffect(() => {
    if (!router.isReady || urlReady) return;
    const timer = window.setTimeout(() => {
      const query = router.query;
      const defaultRange = currentMonthDateRange();
      const nextFilter = {
        tanggal_mulai: typeof query.tanggal_mulai === "string" ? query.tanggal_mulai : defaultRange.tanggal_mulai,
        tanggal_selesai: typeof query.tanggal_selesai === "string" ? query.tanggal_selesai : defaultRange.tanggal_selesai,
        dapur_id: typeof query.dapur_id === "string" ? query.dapur_id : "",
        supplier_id: typeof query.supplier_id === "string" ? query.supplier_id : "",
        status: typeof query.status === "string" ? query.status : "",
        jenis: typeof query.jenis === "string" ? query.jenis : "",
        po_search: typeof query.po_search === "string" ? query.po_search : "",
        search: typeof query.search === "string" ? query.search : "",
      };
      setFilter(nextFilter);
      setSearchInput(nextFilter.search);
      setPage(Math.max(1, Number(query.page) || 1));
      setPageSize([20, 50, 100].includes(Number(query.page_size)) ? Number(query.page_size) : 20);
      setSortBy(typeof query.sort_by === "string" ? query.sort_by : "tanggal_belanja");
      setSortOrder(query.sort_order === "asc" ? "asc" : "desc");
      setUrlReady(true);
    }, 0);
    return () => window.clearTimeout(timer);
  }, [router.isReady, router.query, urlReady]);

  useEffect(() => {
    if (!urlReady) return;
    const query = Object.fromEntries(
      Object.entries({
        ...filter,
        page: String(page),
        page_size: String(pageSize),
        sort_by: sortBy,
        sort_order: sortOrder,
      }).filter(([, value]) => value !== ""),
    );
    router.replace({ pathname: router.pathname, query }, undefined, { shallow: true, scroll: false });
  }, [filter, page, pageSize, router, sortBy, sortOrder, urlReady]);

  useEffect(() => {
    const timer = setTimeout(() => {
      setFilter(current => current.search === searchInput ? current : { ...current, search: searchInput });
      setPage(1);
    }, 350);
    return () => clearTimeout(timer);
  }, [searchInput]);

  useEffect(() => {
    if (!urlReady) return undefined;
    const controller = new AbortController();
    const fetchTransactions = async () => {
      try {
        const response = await belanjaApi.list({
          ...filter,
          tanggal_mulai: filter.tanggal_mulai || undefined,
          tanggal_selesai: filter.tanggal_selesai || undefined,
          dapur_id: filter.dapur_id || undefined,
          supplier_id: filter.supplier_id || undefined,
          status: filter.status || undefined,
          jenis: filter.jenis || undefined,
          po_search: filter.po_search || undefined,
          search: filter.search || undefined,
          sort_by: sortBy,
          sort_order: sortOrder,
          page,
          page_size: pageSize,
        }, { signal: controller.signal });
        if (controller.signal.aborted) return;
        setList(response.data.items);
        setSummary(response.data.summary);
        setTotal(response.data.total);
        setTotalPages(response.data.total_pages);
        setError("");
      } catch (error) {
        if (error.code !== "ERR_CANCELED") {
          setError(error.response?.data?.detail || "Gagal memuat data transaksi belanja.");
        }
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    };
    fetchTransactions();
    return () => controller.abort();
  }, [filter, page, pageSize, refreshKey, sortBy, sortOrder, urlReady]);

  const handleDelete = async (id, nomor, isEstimate = false) => {
    const message = isEstimate
      ? `Hapus estimasi rencana ${nomor}? PO terkait akan diperbarui setelah estimasi dihapus.`
      : `Hapus transaksi ${nomor}?`;
    if (!confirm(message)) return;
    try {
      await belanjaApi.delete(id);
      setSuccess("Transaksi dihapus");
      load();
    } catch (e) {
      setError(e.response?.data?.detail || "Gagal menghapus");
    }
  };

  const handleBayar = async (id) => {
    if (!confirm("Tandai transaksi ini sebagai lunas?")) return;
    try {
      await belanjaApi.bayar(id);
      setSuccess("Transaksi ditandai lunas");
      load();
    } catch (e) {
      setError(e.response?.data?.detail || "Gagal");
    }
  };

  const handleBayarMassal = async () => {
    if (!selected.length) return;
    if (!confirm(`Tandai ${selected.length} transaksi sebagai lunas?`)) return;
    setSaving(true);
    setError("");
    try {
      await Promise.all(selected.map(id => belanjaApi.bayar(id)));
      setSuccess(`${selected.length} transaksi berhasil ditandai lunas`);
      setSelected([]);
      load();
    } catch (e) {
      setError(e.response?.data?.detail || "Sebagian transaksi gagal ditandai lunas");
      load();
    } finally {
      setSaving(false);
    }
  };

  const handleSyncPoHutang = async () => {
    setSyncingPoHutang(true);
    setError("");
    try {
      const response = await belanjaApi.syncPoHutang();
      setSuccess(response.data?.message || "PO, transaksi belanja, dan hutang berhasil disinkronkan.");
      load();
    } catch (e) {
      setError(e.response?.data?.detail || "Gagal menyinkronkan data PO, belanja, dan hutang");
    } finally {
      setSyncingPoHutang(false);
    }
  };

  const handleKonsolidasi = async () => {
    if (!selected.length) { setError("Pilih minimal 1 transaksi"); return; }
    const supplierId = list.find(t => selected.includes(t.id))?.supplier_id;
    if (!supplierId) { setError("Transaksi yang dipilih tidak memiliki supplier"); return; }
    const allSameSup = selected.every(id => list.find(t => t.id === id)?.supplier_id === supplierId);
    if (!allSameSup) { setError("Semua transaksi yang dikonsolidasi harus ke supplier yang sama"); return; }
    setSaving(true);
    try {
      const r = await belanjaApi.konsolidasiHutang({
        supplier_id: supplierId,
        transaksi_ids: selected,
        jatuh_tempo: konsolidasiForm.jatuh_tempo || null,
      });
      setSuccess(`${r.data.message} — Nomor Hutang: ${r.data.nomor_hutang}`);
      setSelected([]);
      setShowKonsolidasi(false);
      load();
    } catch (e) {
      setError(e.response?.data?.detail || "Gagal konsolidasi");
    } finally {
      setSaving(false);
    }
  };

  const toggleSelect = (id) => setSelected(p => p.includes(id) ? p.filter(x => x !== id) : [...p, id]);

  const supplierDateGroups = useMemo(() => {
    const groups = new Map();
    list.forEach(transaction => {
      const supplierName = transaction.supplier_nama || "Supplier tidak diketahui";
      const supplierKey = transaction.supplier_id == null
        ? `name:${supplierName}`
        : `supplier:${transaction.supplier_id}`;
      const key = `${supplierKey}:${transaction.tanggal_belanja}`;
      if (!groups.has(key)) {
        groups.set(key, {
          id: key,
          supplierName,
          date: transaction.tanggal_belanja,
          transactions: [],
        });
      }
      groups.get(key).transactions.push({
        transaction,
        details: [],
        total: Number(transaction.total) || 0,
        isPrimaryGroup: true,
        dapurNames: (transaction.dapur_refs || []).map(kitchen => kitchen.nama),
        poRefs: transaction.po_refs || [],
      });
    });
    return Array.from(groups.values())
      .map(group => ({
        ...group,
        transactions: group.transactions.sort((a, b) => b.transaction.id - a.transaction.id),
        totalActual: group.transactions.reduce(
          (sum, item) => sum + (!item.transaction.is_estimasi ? item.total : 0),
          0,
        ),
        totalEstimate: group.transactions.reduce(
          (sum, item) => sum + (item.transaction.is_estimasi ? item.total : 0),
          0,
        ),
      }))
      .sort((a, b) => b.date.localeCompare(a.date) || a.supplierName.localeCompare(b.supplierName, "id"));
  }, [list]);

  const visibleList = list;
  const visibleActualList = visibleList.filter(transaction => !transaction.is_estimasi);
  const visibleEstimateList = visibleList.filter(transaction => transaction.is_estimasi);
  const unpaidList = visibleActualList.filter(transaction => transaction.status !== "lunas");
  const allUnpaidSelected = unpaidList.length > 0 && unpaidList.every(transaction => selected.includes(transaction.id));
  const toggleSelectAll = () => {
    setSelected(allUnpaidSelected ? [] : unpaidList.map(transaction => transaction.id));
  };
  const totalVisibleValue = Number(summary.total_nilai_aktual) || 0;
  const totalSelected = selected.reduce((sum, id) => sum + (list.find(transaction => transaction.id === id)?.total || 0), 0);
  const isAuditor = user?.role === "auditor";
  const canPayOrConsolidate = !["auditor", "admin_koperasi"].includes(user?.role);

  const toggleExpanded = async (rowKey, transactionId) => {
    const shouldOpen = !expanded[rowKey];
    setExpanded(current => ({ ...current, [rowKey]: shouldOpen }));
    if (!shouldOpen || detailsById[transactionId] || loadingDetails[transactionId]) return;

    setLoadingDetails(current => ({ ...current, [transactionId]: true }));
    try {
      const response = await belanjaApi.get(transactionId);
      setDetailsById(current => ({ ...current, [transactionId]: response.data }));
    } catch (requestError) {
      setError(requestError.response?.data?.detail || "Gagal memuat detail transaksi.");
    } finally {
      setLoadingDetails(current => ({ ...current, [transactionId]: false }));
    }
  };

  return (
    <div>
      <style>{`
        .belanja-row { border: 1px solid var(--color-border); border-radius: 12px; overflow: hidden; margin-bottom: 10px; background: white; }
        .belanja-header { padding: 14px 18px; display: flex; align-items: center; gap: 12px; cursor: pointer; }
        .belanja-detail { background: #f8fafc; border-top: 1px solid var(--color-border); padding: 14px 18px; }
        .alokasi-badge { display: inline-flex; align-items: center; gap: 4px; padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 600; background: rgba(99,102,241,0.1); color: #4f46e5; }
        .check-box { width: 18px; height: 18px; border-radius: 4px; border: 2px solid var(--color-border); cursor: pointer; flex-shrink: 0; display: flex; align-items: center; justify-content: center; }
        .check-box.checked { background: var(--color-primary); border-color: var(--color-primary); color: white; }
      `}</style>

      <div className="page-header">
        <div>
          <h1 className="page-title">🛒 Transaksi Belanja</h1>
          <p className="page-subtitle">Catat pembelian aktual dan alokasi ke PO</p>
        </div>
        <div style={{ display: "flex", gap: 8 }}>
          {canPayOrConsolidate && selected.length > 0 && (
            <>
              <button className="btn btn-success" disabled={saving} onClick={handleBayarMassal}>
                ✓ Lunas {selected.length} Transaksi
              </button>
              <button className="btn btn-warning" disabled={saving} onClick={() => setShowKonsolidasi(true)}>
                🔗 Konsolidasi {selected.length} Transaksi ({formatRupiah(totalSelected)})
              </button>
            </>
          )}
          {!isAuditor && (
            <button className="btn btn-outline" disabled={syncingPoHutang} onClick={handleSyncPoHutang}>
              {syncingPoHutang ? "🔄 Menyinkronkan..." : "🔄 Sinkronkan PO & Hutang"}
            </button>
          )}
          {!isAuditor && <Link href="/belanja/create" className="btn btn-primary">+ Catat Belanja</Link>}
        </div>
      </div>

      {error && <div className="alert alert-error" style={{ marginBottom: 12 }} onClick={() => setError("")}>{error} ✕</div>}
      {success && <div className="alert alert-success" style={{ marginBottom: 12 }} onClick={() => setSuccess("")}>✓ {success} ✕</div>}

      {/* Filter */}
      <div className="card" style={{ marginBottom: 16, padding: "14px 16px" }}>
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(180px, 1fr))", gap: 10, alignItems: "end" }}>
          <div>
            <label className="form-label">Tanggal Mulai</label>
            <input
              type="date"
              className="form-control"
              value={filter.tanggal_mulai}
              onChange={event => updateFilter("tanggal_mulai", event.target.value)}
            />
          </div>
          <div>
            <label className="form-label">Tanggal Sampai</label>
            <input
              type="date"
              className="form-control"
              value={filter.tanggal_selesai}
              onChange={event => updateFilter("tanggal_selesai", event.target.value)}
            />
          </div>
          <div>
            <label className="form-label">Dapur / SPPG</label>
            <select className="form-control" value={filter.dapur_id} onChange={event => updateFilter("dapur_id", event.target.value)}>
              <option value="">Semua Dapur</option>
              {dapurOptions.map(dapur => (
                <option key={dapur.id} value={dapur.id}>{dapur.nama}</option>
              ))}
            </select>
          </div>
          <div>
            <label className="form-label">Supplier</label>
            <select className="form-control" value={filter.supplier_id} onChange={e => updateFilter("supplier_id", e.target.value)}>
              <option value="">Semua Supplier</option>
              {supplierOptions.map(s => <option key={s.id} value={s.id}>{s.nama}</option>)}
            </select>
          </div>
          <div>
            <label className="form-label">Status</label>
            <select className="form-control" value={filter.status} onChange={e => updateFilter("status", e.target.value)}>
              <option value="">Semua</option>
              <option value="draft">Draft</option>
              <option value="lunas">Lunas</option>
              <option value="sebagian">Sebagian</option>
            </select>
          </div>
          <div>
            <label className="form-label">Aktual / Estimasi</label>
            <select className="form-control" value={filter.jenis} onChange={e => updateFilter("jenis", e.target.value)}>
              <option value="">Semua</option>
              <option value="aktual">Aktual</option>
              <option value="estimasi">Estimasi belum dikonfirmasi</option>
            </select>
          </div>
          <div>
            <label className="form-label">Nomor PO</label>
            <input
              type="text"
              className="form-control"
              placeholder="Cari nomor PO"
              value={filter.po_search}
              onChange={event => updateFilter("po_search", event.target.value)}
            />
          </div>
          <div>
            <label className="form-label">Cari BLJ / nota / item</label>
            <input
              type="text"
              className="form-control"
              placeholder="Nomor BLJ, nota, supplier, item..."
              value={searchInput}
              onChange={event => {
                setSelected([]);
                setLoading(true);
                setPage(1);
                setSearchInput(event.target.value);
              }}
            />
          </div>
          <div>
            <label className="form-label">Urutkan</label>
            <select
              className="form-control"
              value={`${sortBy}:${sortOrder}`}
              onChange={event => {
                const [nextSortBy, nextSortOrder] = event.target.value.split(":");
                setSelected([]);
                setLoading(true);
                setPage(1);
                setSortBy(nextSortBy);
                setSortOrder(nextSortOrder);
              }}
            >
              <option value="tanggal_belanja:desc">Tanggal terbaru</option>
              <option value="tanggal_belanja:asc">Tanggal terlama</option>
              <option value="total:desc">Nilai terbesar</option>
              <option value="total:asc">Nilai terkecil</option>
              <option value="nomor_transaksi:asc">Nomor BLJ A-Z</option>
              <option value="created_at:desc">Baru diinput</option>
            </select>
          </div>
          <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              onClick={() => {
                setSelected([]);
                setLoading(true);
                setPage(1);
                setFilter(current => ({
                  ...current,
                  tanggal_mulai: "2020-01-01",
                  tanggal_selesai: new Date().toISOString().slice(0, 10),
                }));
              }}
            >
              Semua Tanggal
            </button>
            <button className="btn btn-ghost" onClick={() => {
              setSelected([]);
              setLoading(true);
              setPage(1);
              setSearchInput("");
              setFilter({
                dapur_id: "",
                supplier_id: "",
                status: "",
                jenis: "",
                po_search: "",
                search: "",
                ...currentMonthDateRange(),
              });
            }}>Reset</button>
          </div>
        </div>
      </div>

      {/* Summary */}
      {total > 0 && (
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(160px, 1fr))", gap: 10, marginBottom: 16 }}>
          {[
            { label: "Jumlah Transaksi", value: summary.jumlah_transaksi, color: "var(--color-primary)", icon: "🛒" },
            { label: "Total Nilai Filter", value: formatRupiah(summary.total_nilai), color: "#374151", icon: "💰" },
            { label: "Sisa Hutang", value: formatRupiah(summary.total_sisa_hutang), color: "#b45309", icon: "📒" },
            { label: "Transaksi Aktual", value: summary.jumlah_transaksi_aktual, color: "var(--color-primary)", icon: "✅" },
            { label: "Nilai Belanja Aktual", value: formatRupiah(totalVisibleValue), color: "#374151", icon: "💰" },
            { label: "Draft Aktual", value: summary.jumlah_transaksi_draft, color: "#f59e0b", icon: "📝" },
            { label: "Estimasi Belum Dikonfirmasi", value: summary.jumlah_estimasi, color: "#b45309", icon: "📋" },
          ].map(c => (
            <div key={c.label} className="card" style={{ padding: "12px 16px" }}>
              <div style={{ fontSize: 11, color: "var(--color-muted)", fontWeight: 600 }}>{c.icon} {c.label}</div>
              <div style={{ fontSize: 20, fontWeight: 800, color: c.color, marginTop: 4 }}>{c.value}</div>
              {c.label === "Estimasi Belum Dikonfirmasi" && (
                <div style={{ fontSize: 11, color: "var(--color-muted)", marginTop: 2 }}>
                  {formatRupiah(summary.total_estimasi)} menunggu nota aktual
                </div>
              )}
            </div>
          ))}
        </div>
      )}

      {/* List */}
      {loading ? (
        <div className="card" style={{ textAlign: "center", padding: 40 }}><div className="spinner" style={{ width: 32, height: 32, margin: "auto" }} /></div>
      ) : visibleList.length === 0 ? (
        <div className="card" style={{ textAlign: "center", padding: 40, color: "var(--color-muted)" }}>
          Tidak ada transaksi belanja yang sesuai filter.<br />
          <Link href="/belanja/create" className="btn btn-primary" style={{ marginTop: 16 }}>+ Catat Pertama</Link>
        </div>
      ) : (
        <>
          {canPayOrConsolidate && <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 10 }}>
            <input
              type="checkbox"
              checked={allUnpaidSelected}
              onChange={toggleSelectAll}
              disabled={!unpaidList.length || saving}
              style={{ width: 18, height: 18, cursor: unpaidList.length ? "pointer" : "default" }}
            />
            <span style={{ fontSize: 13, fontWeight: 700, color: "var(--color-muted)" }}>
              Pilih transaksi belum lunas di halaman ini ({unpaidList.length})
            </span>
          </div>}
          {supplierDateGroups.map(dateGroup => (
            <section
              key={dateGroup.id}
              className="belanja-row"
              style={{ marginBottom: 14, borderLeft: "4px solid var(--color-primary)" }}
            >
              <div className="belanja-header" style={{ cursor: "default", justifyContent: "space-between" }}>
                <div>
                  <strong style={{ fontSize: 13 }}>🏭 {dateGroup.supplierName} · 📅 {formatDate(dateGroup.date)}</strong>
                  <div style={{ fontSize: 12, color: "var(--color-muted)", marginTop: 3 }}>
                    {dateGroup.transactions.length} transaksi
                  </div>
                </div>
                <div style={{ textAlign: "right" }}>
                  {dateGroup.totalActual > 0 && (
                    <strong style={{ display: "block", fontSize: 16, color: "var(--color-primary)" }}>
                      Aktual {formatRupiah(dateGroup.totalActual)}
                    </strong>
                  )}
                  {dateGroup.totalEstimate > 0 && (
                    <span style={{ display: "block", fontSize: 12, color: "#b45309" }}>
                      Estimasi belum dibeli {formatRupiah(dateGroup.totalEstimate)}
                    </span>
                  )}
                </div>
              </div>
              {dateGroup.transactions.map(({ transaction: t, details, total, isPrimaryGroup, dapurNames, poRefs }) => {
                const sc = STATUS_COLOR[t.status] || STATUS_COLOR.draft;
                const rowKey = `${t.id}-${filter.dapur_id || "all"}`;
                const isExpanded = expanded[rowKey];
                const isSelected = selected.includes(t.id);
                const transactionDetails = detailsById[t.id]?.details || [];
                const receiptLabels = t.receipt_numbers || (t.nomor_nota_supplier ? [t.nomor_nota_supplier] : []);
                return (
                  <div key={rowKey} style={{ padding: "10px 14px", borderTop: "1px solid var(--color-border)" }}>
                    <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
                      {isPrimaryGroup && canPayOrConsolidate && !t.is_estimasi && t.status !== "lunas" && (
                        <div
                          className={`check-box ${isSelected ? "checked" : ""}`}
                          onClick={() => toggleSelect(t.id)}
                        >
                          {isSelected && "✓"}
                        </div>
                      )}
                      <div
                        style={{ flex: 1, minWidth: 0, cursor: "pointer" }}
                        onClick={() => toggleExpanded(rowKey, t.id)}
                      >
                        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                          <span style={{ fontWeight: 800, color: "var(--color-primary)", fontSize: 14 }}>{t.nomor_transaksi}</span>
                          <span style={{ padding: "2px 8px", borderRadius: 99, fontSize: 11, fontWeight: 700, background: sc.bg, color: sc.text }}>{sc.label}</span>
                          {t.is_estimasi && (
                            <span style={{ padding: "2px 8px", borderRadius: 99, fontSize: 11, fontWeight: 700, background: "#fff7ed", color: "#b45309" }}>
                              ESTIMASI · BELUM DIBELI
                            </span>
                          )}
                          {t.diinput_terlambat && (
                            <span
                              title={`Tanggal nota lebih lama ${t.hari_terlambat_input} hari dari tanggal input.`}
                              style={{ padding: "2px 8px", borderRadius: 99, fontSize: 11, fontWeight: 700, background: "#fef2f2", color: "#b91c1c" }}
                            >
                              DIINPUT TERLAMBAT · {t.hari_terlambat_input} HARI
                            </span>
                          )}
                          {receiptLabels.length > 0 && (
                            <span style={{ padding: "2px 8px", borderRadius: 99, fontSize: 11, fontWeight: 700, background: "#ecfdf5", color: "#047857" }}>
                              🧾 {receiptLabels.join(", ")}
                            </span>
                          )}
                          {t.hutang_id && (
                            <span style={{ padding: "2px 8px", borderRadius: 99, fontSize: 11, background: "rgba(99,102,241,0.1)", color: "#4f46e5" }}>
                              🔗 {t.hutang_nomor || "Hutang"}{t.hutang_sisa > 0 ? ` · Sisa ${formatRupiah(t.hutang_sisa)}` : ""}
                            </span>
                          )}
                        </div>
                        <div style={{ fontSize: 12, color: "var(--color-muted)", marginTop: 3 }}>
                          🏠 {dapurNames.join(", ") || "Dapur tidak diketahui"} · {t.jumlah_item || 0} item
                          {poRefs?.length > 0 && (
                            <> · {poRefs.map((ref, idx) => (
                              <span key={ref.po_id}>
                                {idx > 0 ? ", " : ""}
                                📋 {ref.nomor_po}{ref.tanggal_po && ref.tanggal_po !== t.tanggal_belanja ? ` (Tgl PO ${formatDate(ref.tanggal_po)})` : ""}
                              </span>
                            ))}</>
                          )}
                        </div>
                      </div>
                      <div style={{ textAlign: "right", flexShrink: 0 }}>
                        <div style={{ fontWeight: 900, fontSize: 16, color: "var(--color-primary)" }}>{formatRupiah(total)}</div>
                        <div style={{ display: "flex", gap: 6, marginTop: 6, justifyContent: "flex-end", flexWrap: "wrap" }}>
                          <Link href={`/belanja/${t.id}`} className="btn btn-ghost btn-sm">Detail</Link>
                          {t.is_estimasi && t.auto_po_id && (
                            <Link href={`/po/${t.auto_po_id}#supplier-receipts`} className="btn btn-primary btn-sm">Catat nota di PO</Link>
                          )}
                          {isPrimaryGroup && canPayOrConsolidate && !t.is_estimasi && t.status === "draft" && (
                            <button className="btn btn-success btn-sm" onClick={() => handleBayar(t.id)}>✓ Lunas</button>
                          )}
                          {isPrimaryGroup && !["auditor", "admin_koperasi"].includes(user?.role) && (
                            <button className="btn btn-sm" style={{ background: "rgba(239,68,68,0.08)", color: "#dc2626" }} onClick={() => handleDelete(t.id, t.nomor_transaksi, t.is_estimasi)}>🗑️</button>
                          )}
                        </div>
                      </div>
                    </div>

                    {isExpanded && (
                      <div className="belanja-detail" style={{ margin: "10px -14px -10px" }}>
                        {loadingDetails[t.id] ? (
                          <div style={{ padding: 14, color: "var(--color-muted)", fontSize: 13 }}>Memuat detail transaksi...</div>
                        ) : transactionDetails.length === 0 ? (
                          <div style={{ padding: 14, color: "var(--color-muted)", fontSize: 13 }}>Tidak ada detail item.</div>
                        ) : <table style={{ width: "100%", fontSize: 12, borderCollapse: "collapse" }}>
                          <thead>
                            <tr style={{ background: "#f1f5f9" }}>
                              <th style={{ padding: "6px 8px", textAlign: "left" }}>Item</th>
                              <th style={{ padding: "6px 8px", textAlign: "right" }}>{t.is_estimasi ? "Qty Rencana" : "Qty Beli"}</th>
                              <th style={{ padding: "6px 8px", textAlign: "right" }}>Harga</th>
                              <th style={{ padding: "6px 8px", textAlign: "right" }}>Subtotal</th>
                              <th style={{ padding: "6px 8px" }}>Alokasi PO</th>
                            </tr>
                          </thead>
                          <tbody>
                            {transactionDetails.map(d => (
                              <tr key={d.id} style={{ borderTop: "1px solid #e2e8f0" }}>
                                <td style={{ padding: "6px 8px", fontWeight: 600 }}>{d.nama_item}</td>
                                <td style={{ padding: "6px 8px", textAlign: "right" }}>{d.qty_beli} {d.satuan}</td>
                                <td style={{ padding: "6px 8px", textAlign: "right" }} className="rupiah">{formatRupiah(d.harga_satuan)}</td>
                                <td style={{ padding: "6px 8px", textAlign: "right" }} className="rupiah">{formatRupiah(d.subtotal)}</td>
                                <td style={{ padding: "6px 8px" }}>
                                  {d.alokasi.map(a => (
                                    <Link key={a.id} href={`/po/${a.po_id}#supplier-receipts`} className="alokasi-badge" style={{ marginRight: 4, marginBottom: 2, display: "inline-flex", textDecoration: "none" }}>
                                      {a.nomor_po}: {a.qty_alokasi} {a.satuan_po || d.satuan}
                                    </Link>
                                  ))}
                                  {!d.alokasi.length && <span style={{ color: "#94a3b8", fontSize: 11 }}>Belum dialokasikan ke PO</span>}
                                </td>
                              </tr>
                            ))}
                          </tbody>
                        </table>}
                      </div>
                    )}
                  </div>
                );
              })}
            </section>
          ))}
        </>
      )}

      {total > 0 && (
        <div className="card" style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, marginTop: 16, flexWrap: "wrap" }}>
          <span style={{ fontSize: 13, color: "var(--color-muted)" }}>
            Menampilkan {(page - 1) * pageSize + 1}–{Math.min(page * pageSize, total)} dari {total} transaksi
          </span>
          <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
            <label htmlFor="belanja-page-size" style={{ fontSize: 12, color: "var(--color-muted)" }}>Baris per halaman</label>
            <select
              id="belanja-page-size"
              className="form-control"
              style={{ width: 82 }}
              value={pageSize}
              onChange={event => {
                setSelected([]);
                setLoading(true);
                setPageSize(Number(event.target.value));
                setPage(1);
              }}
            >
              {[20, 50, 100].map(size => <option key={size} value={size}>{size}</option>)}
            </select>
            <button
              className="btn btn-ghost"
              disabled={page <= 1 || loading}
              onClick={() => { setSelected([]); setLoading(true); setPage(value => value - 1); }}
            >
              Sebelumnya
            </button>
            <span style={{ fontSize: 12, minWidth: 80, textAlign: "center" }}>Halaman {page} / {totalPages}</span>
            <button
              className="btn btn-ghost"
              disabled={page >= totalPages || loading}
              onClick={() => { setSelected([]); setLoading(true); setPage(value => value + 1); }}
            >
              Berikutnya
            </button>
          </div>
        </div>
      )}

      {/* Modal Konsolidasi */}
      {showKonsolidasi && (
        <div style={{ position: "fixed", inset: 0, background: "rgba(0,0,0,0.5)", zIndex: 999, display: "flex", alignItems: "center", justifyContent: "center" }}>
          <div style={{ background: "white", borderRadius: 16, padding: 28, width: 440, boxShadow: "0 20px 60px rgba(0,0,0,0.2)" }}>
            <div style={{ fontSize: 18, fontWeight: 800, marginBottom: 16 }}>🔗 Konsolidasi Hutang Supplier</div>
            <div style={{ fontSize: 13, color: "var(--color-muted)", marginBottom: 16 }}>
              {selected.length} transaksi akan digabung menjadi 1 hutang supplier senilai <strong>{formatRupiah(totalSelected)}</strong>
            </div>
            <div className="form-group">
              <label className="form-label">Jatuh Tempo (opsional)</label>
              <input type="date" className="form-control" value={konsolidasiForm.jatuh_tempo} onChange={e => setKonsolidasiForm(p => ({ ...p, jatuh_tempo: e.target.value }))} />
            </div>
            <div style={{ display: "flex", gap: 8, marginTop: 20 }}>
              <button className="btn btn-ghost" style={{ flex: 1 }} onClick={() => setShowKonsolidasi(false)}>Batal</button>
              <button className="btn btn-primary" style={{ flex: 1 }} disabled={saving} onClick={handleKonsolidasi}>
                {saving ? "Memproses..." : "🔗 Konsolidasi"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

BelanjaIndex.title = "Transaksi Belanja";
