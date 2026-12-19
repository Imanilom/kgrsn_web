import { useEffect, useMemo, useState } from "react";
import { useRouter } from "next/router";
import { belanjaHarianApi, dapurApi } from "@/lib/api";
import { formatDate, formatRupiah } from "@/components/Layout";
import Link from "next/link";
import {
  BarChart,
  Bar,
  CartesianGrid,
  XAxis,
  YAxis,
  Tooltip,
  ResponsiveContainer,
} from "recharts";

const CAUSE_LABELS = {
  belanja_belum_masuk: "Belanja belum masuk",
  tidak_ada_di_invoice: "Tidak ada di invoice",
  nama_satuan_beda: "Nama/satuan beda",
  harga_beda: "Harga beda",
  qty_beda: "Qty beda",
  pembulatan: "Pembulatan",
};

function formatDifference(value) {
  const number = Math.round(Number(value || 0));
  if (number === 0) return "Rp 0";
  return `${number > 0 ? "+" : "-"}${formatRupiah(Math.abs(number)).replace("Rp ", "Rp ")}`;
}

function differenceStyle(value) {
  const number = Math.round(Number(value || 0));
  if (number > 0) return { color: "#f59e0b", background: "#fffbeb" };
  if (number < 0) return { color: "#dc2626", background: "#fef2f2" };
  return { color: "#64748b", background: "#f8fafc" };
}

function getInitialDateRange() {
  const now = new Date();
  const from = new Date(now);
  from.setDate(now.getDate() - 28);
  return [
    `${from.getFullYear()}-${String(from.getMonth() + 1).padStart(2, "0")}-${String(from.getDate()).padStart(2, "0")}`,
    `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`,
  ];
}

function getWeekEnd(startDate) {
  const date = new Date(`${startDate}T00:00:00`);
  date.setDate(date.getDate() + 6);
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}`;
}

function ReviewStatusControl({ row, week, onSave }) {
  const [status, setStatus] = useState(row.status_review || "belum_dicek");
  const [catatan, setCatatan] = useState(row.catatan_review || "");

  return (
    <div style={{ display: "grid", gap: 6, minWidth: 210 }}>
      <select
        className="form-control"
        value={status}
        onChange={event => setStatus(event.target.value)}
        aria-label="Status tindak lanjut"
      >
        <option value="belum_dicek">Belum dicek</option>
        <option value="sudah_dikoreksi">Sudah dikoreksi</option>
        <option value="diabaikan">Diabaikan</option>
      </select>
      <input
        className="form-control"
        value={catatan}
        onChange={event => setCatatan(event.target.value)}
        placeholder="Catatan"
      />
      <button
        type="button"
        className="btn btn-ghost btn-sm"
        onClick={() => onSave({
          tanggal_mulai: week.tanggal_mulai,
          tanggal_selesai: week.tanggal_selesai,
          dapur_id: row.dapur_ids?.[0] || null,
          kunci_item: row.kunci_item,
          nama_item: row.nama_item,
          satuan: row.satuan,
          status,
          catatan,
        })}
      >
        Simpan status
      </button>
    </div>
  );
}

export default function RingkasanMingguanBelanja() {
  const router = useRouter();
  const [initialFrom, initialTo] = getInitialDateRange();
  const [dapurs, setDapurs] = useState([]);
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [searchText, setSearchText] = useState("");
  const [debouncedSearch, setDebouncedSearch] = useState("");
  const [drawer, setDrawer] = useState(null);
  const [drawerTab, setDrawerTab] = useState("Belanja");
  const [highlightKey, setHighlightKey] = useState("");
  const [openFilter, setOpenFilter] = useState(false);
  const [filter, setFilter] = useState({
    tanggal_dari: initialFrom,
    tanggal_sampai: initialTo,
    dapur_ids: [],
    penyebab: [],
    hanya_selisih: true,
    min_abs: 0,
    sort: "selisih_desc",
    group_pairs: true,
    status_review: "",
  });

  useEffect(() => {
    let active = true;
    dapurApi.list({ is_active: true })
      .then(response => { if (active) setDapurs(response.data || []); })
      .catch(() => { if (active) setError("Gagal memuat daftar dapur"); });
    return () => { active = false; };
  }, []);

  useEffect(() => {
    if (!router.isReady) return;
    const get = key => Array.isArray(router.query[key]) ? router.query[key][0] : router.query[key];
    const ids = (get("dapur_ids") || "").split(",").filter(Boolean);
    const causes = (get("penyebab") || "").split(",").filter(Boolean);
    Promise.resolve().then(() => {
      setFilter(previous => ({
        ...previous,
        tanggal_dari: get("dari") || previous.tanggal_dari,
        tanggal_sampai: get("sampai") || previous.tanggal_sampai,
        dapur_ids: ids,
        penyebab: causes,
        hanya_selisih: get("hanya_selisih") !== "false",
        min_abs: Number(get("min_abs")) || 0,
        sort: get("sort") || "selisih_desc",
        group_pairs: get("group_pairs") !== "false",
        status_review: get("status_review") || "",
      }));
      setSearchText(get("q") || "");
      setDebouncedSearch(get("q") || "");
    });
  }, [router.isReady]);

  useEffect(() => {
    const timer = setTimeout(() => setDebouncedSearch(searchText), 350);
    return () => clearTimeout(timer);
  }, [searchText]);

  useEffect(() => {
    if (!router.isReady) return;
    const query = { ...router.query };
    if (filter.tanggal_dari) query.dari = filter.tanggal_dari;
    if (filter.tanggal_sampai) query.sampai = filter.tanggal_sampai;
    if (filter.dapur_ids.length) query.dapur_ids = filter.dapur_ids.join(",");
    else delete query.dapur_ids;
    if (filter.penyebab.length) query.penyebab = filter.penyebab.join(",");
    else delete query.penyebab;
    query.hanya_selisih = String(filter.hanya_selisih);
    query.min_abs = String(filter.min_abs);
    query.sort = filter.sort;
    query.group_pairs = String(filter.group_pairs);
    if (filter.status_review) query.status_review = filter.status_review;
    else delete query.status_review;
    if (debouncedSearch) query.q = debouncedSearch;
    else delete query.q;
    router.replace({ pathname: router.pathname, query }, undefined, { shallow: true });
  }, [
    router.isReady,
    filter.tanggal_dari,
    filter.tanggal_sampai,
    filter.dapur_ids,
    filter.penyebab,
    filter.hanya_selisih,
    filter.min_abs,
    filter.sort,
    filter.group_pairs,
    filter.status_review,
    debouncedSearch,
  ]);

  useEffect(() => {
    if (!filter.tanggal_dari || !filter.tanggal_sampai) return;
    const controller = new AbortController();
    let active = true;
    Promise.resolve().then(() => {
      if (!active) return;
      setLoading(true);
      setError("");
      belanjaHarianApi.weeklySummary({
        tanggal_dari: filter.tanggal_dari,
        tanggal_sampai: filter.tanggal_sampai,
        dapur_ids: filter.dapur_ids.join(","),
        hanya_selisih: filter.hanya_selisih,
        penyebab: filter.penyebab.join(","),
        q: debouncedSearch,
        min_abs: filter.min_abs,
        sort: filter.sort,
        group_pairs: filter.group_pairs,
        status_review: filter.status_review,
      }, { signal: controller.signal })
        .then(response => { if (active) setData(response.data); })
        .catch(requestError => {
          if (active && requestError.name !== "CanceledError" && requestError.code !== "ERR_CANCELED") {
            setError(requestError.response?.data?.detail || "Gagal memuat ringkasan mingguan");
          }
        })
        .finally(() => { if (active) setLoading(false); });
    });
    return () => { active = false; controller.abort(); };
  }, [
    filter.tanggal_dari,
    filter.tanggal_sampai,
    filter.dapur_ids,
    filter.penyebab,
    filter.hanya_selisih,
    filter.min_abs,
    filter.sort,
    filter.group_pairs,
    filter.status_review,
    debouncedSearch,
  ]);

  const summary = data?.summary || {};
  const causes = data?.ringkasan_penyebab || { jumlah: {}, nominal: {} };
  const items = useMemo(() => data?.items || [], [data]);

  const filteredTotal = useMemo(() => items.reduce((acc, row) => {
    acc.actual += Number(row.belanja_aktual || 0);
    acc.invoice += Number(row.modal_invoice || 0);
    acc.diff += Math.round(Number(row.selisih || 0));
    return acc;
  }, { actual: 0, invoice: 0, diff: 0 }), [items]);

  const updateFilter = (field, value) => setFilter(current => ({ ...current, [field]: value }));

  const toggleDapur = id => {
    const value = String(id);
    setFilter(current => ({
      ...current,
      dapur_ids: current.dapur_ids.includes(value)
        ? current.dapur_ids.filter(item => item !== value)
        : [...current.dapur_ids, value],
    }));
  };

  const toggleCause = cause => {
    setFilter(current => ({
      ...current,
      penyebab: current.penyebab.includes(cause)
        ? current.penyebab.filter(item => item !== cause)
        : [...current.penyebab, cause],
    }));
  };

  const selectWeek = week => {
    setFilter(current => ({
      ...current,
      tanggal_dari: week.tanggal_mulai,
      tanggal_sampai: week.tanggal_selesai,
    }));
  };

  const openCorrectionDrawer = row => {
    setHighlightKey(row.kunci_item);
    setDrawer(row);
    setDrawerTab(row.jenis === "grup" ? "Belanja" : "Belanja");
  };

  const saveReview = async payload => {
    try {
      await belanjaHarianApi.saveWeeklyReview(payload);
      setError("");
    } catch (requestError) {
      setError(requestError.response?.data?.detail || "Gagal menyimpan status tindak lanjut");
    }
  };

  const saveAlias = async row => {
    const sourceRows = row.jenis === "grup" ? row.baris || [] : [row];
    try {
      await Promise.all(sourceRows.map(source => belanjaHarianApi.saveWeeklyAlias({
        nama_normalized: source.nama_normalized,
        satuan_normalized: source.satuan_normalized,
        nama_tampil: source.nama_item,
        satuan_tampil: source.satuan,
        target_item_id: source.item_id,
      })));
      setError("");
    } catch (requestError) {
      setError(requestError.response?.data?.detail || "Gagal menyimpan alias item");
    }
  };

  const exportCSV = () => {
    const header = ["Item", "Satuan", "Dapur", "Belanja Aktual", "Modal Invoice", "Selisih", "Penyebab"];
    const rows = items.map(row => [
      row.nama_item,
      row.satuan || "-",
      (row.dapur_names || []).join(" / "),
      Math.round(row.belanja_aktual || 0),
      Math.round(row.modal_invoice || 0),
      Math.round(row.selisih || 0),
      CAUSE_LABELS[row.penyebab] || row.penyebab || "",
    ]);
    const csv = [header, ...rows].map(row => row.map(value => `"${String(value).replace(/"/g, '""')}"`).join(",")).join("\n");
    const blob = new Blob([csv], { type: "text/csv;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `ringkasan-belanja-${filter.tanggal_dari}-${filter.tanggal_sampai}.csv`;
    link.click();
    URL.revokeObjectURL(url);
  };

  const drawerSources = useMemo(() => {
    if (!drawer) return { Invoice: [], PO: [], Belanja: [] };
    const rows = drawer.jenis === "grup" ? drawer.baris || [] : [drawer];
    return {
      Invoice: rows.flatMap(row => row.invoice_sources || []),
      PO: rows.flatMap(row => row.po_sources || []),
      Belanja: rows.flatMap(row => row.belanja_sources || []),
    };
  }, [drawer]);

  return (
    <div>
      <div className="page-header">
        <div>
          <h1 className="page-title">📊 Ringkasan Belanja Mingguan</h1>
          <p className="page-subtitle">Bandingkan Belanja Aktual vs Modal Invoice per minggu dan item</p>
        </div>
        <button type="button" className="btn btn-ghost" onClick={exportCSV} disabled={loading || items.length === 0}>
          ⬇ Ekspor CSV
        </button>
      </div>

      {error && <div className="alert alert-error" style={{ marginBottom: 16 }}>{error}</div>}

      <div className="card" style={{ marginBottom: 20, overflow: "visible" }}>
        <div className="filter-bar" style={{ flexWrap: "wrap", gap: 10 }}>
          <div style={{ position: "relative", minWidth: 220 }}>
            <button type="button" className="form-control" style={{ width: "100%", textAlign: "left" }} onClick={() => setOpenFilter(value => !value)}>
              {filter.dapur_ids.length === 0
                ? "Semua Dapur"
                : `${filter.dapur_ids.length} Dapur dipilih`}
              <span style={{ float: "right" }}>▾</span>
            </button>
            {openFilter && (
              <div style={{ position: "absolute", zIndex: 30, top: "calc(100% + 6px)", left: 0, width: 280, maxHeight: 260, overflowY: "auto", background: "white", border: "1px solid var(--color-border)", borderRadius: 10, boxShadow: "0 10px 30px rgba(15,23,42,.12)", padding: 8 }}>
                <label style={{ display: "flex", alignItems: "center", gap: 8, padding: "7px 8px", cursor: "pointer" }}>
                  <input type="checkbox" checked={filter.dapur_ids.length === 0} onChange={() => updateFilter("dapur_ids", [])} />
                  <strong>Semua Dapur</strong>
                </label>
                {dapurs.map(dapur => (
                  <label key={dapur.id} style={{ display: "flex", alignItems: "center", gap: 8, padding: "7px 8px", cursor: "pointer" }}>
                    <input type="checkbox" checked={filter.dapur_ids.includes(String(dapur.id))} onChange={() => toggleDapur(dapur.id)} />
                    {dapur.nama}
                  </label>
                ))}
                <button type="button" className="btn btn-primary btn-sm" style={{ width: "100%", marginTop: 6 }} onClick={() => setOpenFilter(false)}>Terapkan</button>
              </div>
            )}
          </div>

          <label style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 12, color: "var(--color-muted)" }}>
            Dari
            <input type="date" className="form-control" value={filter.tanggal_dari} onChange={event => updateFilter("tanggal_dari", event.target.value)} />
          </label>
          <label style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 12, color: "var(--color-muted)" }}>
            S/d
            <input type="date" className="form-control" value={filter.tanggal_sampai} onChange={event => updateFilter("tanggal_sampai", event.target.value)} />
          </label>
          <input
            className="form-control"
            style={{ width: 220 }}
            value={searchText}
            onChange={event => setSearchText(event.target.value)}
            placeholder="Cari nama item..."
          />
          <select className="form-control" style={{ width: 120 }} value={String(filter.min_abs)} onChange={event => updateFilter("min_abs", Number(event.target.value))}>
            <option value="0">Semua nilai</option>
            <option value="1000">Min Rp 1.000</option>
            <option value="10000">Min Rp 10.000</option>
            <option value="100000">Min Rp 100.000</option>
          </select>
          <select className="form-control" style={{ width: 150 }} value={filter.sort} onChange={event => updateFilter("sort", event.target.value)}>
            <option value="selisih_desc">Selisih terbesar</option>
            <option value="selisih_asc">Selisih terkecil</option>
            <option value="nama">Nama item</option>
          </select>
          <select className="form-control" style={{ width: 160 }} value={filter.status_review} onChange={event => updateFilter("status_review", event.target.value)}>
            <option value="">Semua status review</option>
            <option value="belum_dicek">Belum dicek</option>
            <option value="sudah_dikoreksi">Sudah dikoreksi</option>
            <option value="diabaikan">Diabaikan</option>
          </select>
          <label style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 12 }}>
            <input type="checkbox" checked={!filter.hanya_selisih} onChange={event => updateFilter("hanya_selisih", !event.target.checked)} />
            Tampilkan semua item
          </label>
          <label style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 12 }}>
            <input type="checkbox" checked={filter.group_pairs} onChange={event => updateFilter("group_pairs", event.target.checked)} />
            Kelompokkan nama/satuan beda
          </label>
        </div>
      </div>

      {loading ? (
        <div className="card" style={{ padding: 20 }}>
          {[1, 2, 3].map(index => <div key={index} style={{ height: 54, marginBottom: 10, borderRadius: 8, background: "#f1f5f9" }} />)}
        </div>
      ) : data ? (
        <>
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(180px, 1fr))", gap: 16, marginBottom: 20 }}>
            {[
              { label: "Belanja Aktual", value: summary.belanja_aktual, accent: "#3b82f6" },
              { label: "Modal Invoice", value: summary.modal_invoice, accent: "#8b5cf6" },
              { label: "Selisih Total", value: summary.selisih, accent: summary.selisih >= 0 ? "#f59e0b" : "#ef4444", difference: true },
              { label: "Selisih Nyata", value: summary.selisih_nyata, accent: "#ef4444", difference: true },
              { label: "Netto Nol", value: summary.netto_nol, accent: "#64748b", difference: true },
            ].map(card => (
              <div key={card.label} className="card" style={{ padding: 16, borderTop: `3px solid ${card.accent}` }}>
                <div style={{ color: "var(--color-muted)", fontSize: 12, marginBottom: 6 }}>{card.label}</div>
                <div style={{ fontWeight: 800, fontSize: 18 }}>
                  {card.difference ? formatDifference(card.value) : formatRupiah(card.value)}
                </div>
              </div>
            ))}
          </div>

          <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginBottom: 16 }}>
            {Object.keys(CAUSE_LABELS).map(cause => (
              <button
                key={cause}
                type="button"
                className="btn btn-ghost btn-sm"
                style={{
                  borderColor: filter.penyebab.includes(cause) ? "#6366f1" : "var(--color-border)",
                  background: filter.penyebab.includes(cause) ? "#eef2ff" : "white",
                }}
                onClick={() => toggleCause(cause)}
              >
                {CAUSE_LABELS[cause]} · {causes.jumlah?.[cause] || 0} · {formatDifference(causes.nominal?.[cause] || 0)}
              </button>
            ))}
          </div>

          {data.weeks?.length > 1 && (
            <div className="card" style={{ marginBottom: 20, padding: 16 }}>
              <div style={{ fontWeight: 800, marginBottom: 8 }}>Selisih nyata per minggu</div>
              <ResponsiveContainer width="100%" height={220}>
                <BarChart data={data.weeks.map(week => ({ ...week, label: formatDate(week.tanggal_mulai) }))}>
                  <CartesianGrid strokeDasharray="3 3" />
                  <XAxis dataKey="label" tick={{ fontSize: 11 }} />
                  <YAxis tickFormatter={value => `${Math.round(value / 1000)}rb`} tick={{ fontSize: 11 }} />
                  <Tooltip formatter={value => formatRupiah(value)} />
                  <Bar dataKey="selisih_nyata" fill="#ef4444" name="Selisih nyata" onClick={(_, index) => selectWeek(data.weeks[index])} />
                </BarChart>
              </ResponsiveContainer>
            </div>
          )}

          <div className="card" style={{ marginBottom: 20 }}>
            <div className="card-header">
              <div className="card-title">Ringkasan per Minggu</div>
              <div style={{ color: "var(--color-muted)", fontSize: 12 }}>Positif = belanja aktual lebih besar dari modal invoice</div>
            </div>
            <div className="table-wrapper">
              <table>
                <thead>
                  <tr>
                    <th>Minggu</th>
                    <th style={{ textAlign: "right" }}>Belanja Aktual</th>
                    <th style={{ textAlign: "right" }}>Modal Invoice</th>
                    <th style={{ textAlign: "right" }}>Selisih</th>
                    <th style={{ textAlign: "right" }}>Selisih Nyata</th>
                    <th style={{ textAlign: "right" }}>Netto Nol</th>
                  </tr>
                </thead>
                <tbody>
                  {data.weeks.map(week => (
                    <tr key={week.tanggal_mulai} style={{ cursor: "pointer" }} onClick={() => selectWeek(week)}>
                      <td style={{ fontWeight: 700 }}>{formatDate(week.tanggal_mulai)} - {formatDate(week.tanggal_selesai)}</td>
                      <td style={{ textAlign: "right" }}>{formatRupiah(week.belanja_aktual)}</td>
                      <td style={{ textAlign: "right" }}>{formatRupiah(week.modal_invoice)}</td>
                      <td style={{ textAlign: "right", fontWeight: 700 }}>{formatDifference(week.selisih)}</td>
                      <td style={{ textAlign: "right", color: "#dc2626", fontWeight: 700 }}>{formatDifference(week.selisih_nyata)}</td>
                      <td style={{ textAlign: "right", color: "#64748b" }}>{formatDifference(week.netto_nol)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>

          <div className="card">
            <div className="card-header">
              <div>
                <div className="card-title">Selisih per Item / Kelompok</div>
                <div style={{ color: "var(--color-muted)", fontSize: 12, marginTop: 4 }}>
                  {items.length} baris ditampilkan dari rentang terpilih · Positif = belanja aktual lebih besar dari modal invoice
                </div>
              </div>
            </div>
            <div className="table-wrapper">
              <table>
                <thead style={{ position: "sticky", top: 0, zIndex: 2 }}>
                  <tr>
                    <th>Item</th>
                    <th>Satuan</th>
                    <th>Dapur</th>
                    <th style={{ textAlign: "right" }}>Belanja Aktual</th>
                    <th style={{ textAlign: "right" }}>Modal Invoice</th>
                    <th style={{ textAlign: "right" }}>Selisih</th>
                    <th>Penyebab</th>
                    <th>Aksi</th>
                  </tr>
                </thead>
                <tbody>
                  {items.map(row => (
                    <tr
                      key={row.kunci_item || row.group_id}
                      style={{
                        background: highlightKey === row.kunci_item ? "#eef2ff" : undefined,
                        boxShadow: highlightKey === row.kunci_item ? "inset 4px 0 #6366f1" : undefined,
                      }}
                    >
                      <td style={{ fontWeight: 700, minWidth: 220 }}>
                        {row.jenis === "grup" ? (
                          <details>
                            <summary style={{ cursor: "pointer", color: "#6366f1" }}>{row.nama_item}</summary>
                            <div style={{ marginTop: 8, display: "grid", gap: 6, fontSize: 12 }}>
                              {(row.baris || []).map((subrow, index) => (
                                <div key={`${subrow.kunci_item}-${index}`} style={{ borderLeft: "3px solid #e2e8f0", paddingLeft: 8 }}>
                                  <strong>{subrow.nama_item}</strong> · {subrow.satuan || "-"} · {formatDifference(subrow.selisih)}
                                </div>
                              ))}
                            </div>
                          </details>
                        ) : row.nama_item}
                      </td>
                      <td>{row.satuan || "-"}</td>
                      <td>{(row.dapur_names || []).join(", ") || "-"}</td>
                      <td style={{ textAlign: "right" }}>{formatRupiah(row.belanja_aktual)}</td>
                      <td style={{ textAlign: "right" }}>{formatRupiah(row.modal_invoice)}</td>
                      <td style={{ textAlign: "right" }}>
                        <span style={{ display: "inline-block", borderRadius: 999, padding: "4px 8px", fontWeight: 800, ...differenceStyle(row.selisih) }}>
                          {formatDifference(row.selisih)}
                        </span>
                      </td>
                      <td>
                        <span style={{ fontSize: 11, fontWeight: 700, borderRadius: 999, padding: "4px 8px", background: "#eef2ff", color: "#4f46e5" }}>
                          {CAUSE_LABELS[row.penyebab] || row.penyebab || "Belum diklasifikasi"}
                        </span>
                      </td>
                      <td style={{ minWidth: 230 }}>
                        {row.jenis === "grup" && (
                          <button type="button" className="btn btn-ghost btn-sm" onClick={() => saveAlias(row)} style={{ marginRight: 6 }}>
                            Anggap sama
                          </button>
                        )}
                        <button type="button" className="btn btn-primary btn-sm" onClick={() => openCorrectionDrawer(row)}>
                          Buka sumber koreksi
                        </button>
                        <div style={{ marginTop: 8 }}>
                          <ReviewStatusControl
                            key={`${row.kunci_item}-${row.status_review}-${row.catatan_review}`}
                            row={row}
                            week={{
                              tanggal_mulai: row.minggu_mulai && row.minggu_mulai !== "all"
                                ? row.minggu_mulai
                                : data.tanggal_dari,
                              tanggal_selesai: row.minggu_mulai && row.minggu_mulai !== "all"
                                ? getWeekEnd(row.minggu_mulai)
                                : data.tanggal_sampai,
                            }}
                            onSave={saveReview}
                          />
                        </div>
                      </td>
                    </tr>
                  ))}
                  {items.length === 0 && (
                    <tr><td colSpan={8} style={{ textAlign: "center", padding: 24, color: "var(--color-muted)" }}>Tidak ada baris sesuai filter.</td></tr>
                  )}
                </tbody>
                {items.length > 0 && (
                  <tfoot>
                    <tr style={{ fontWeight: 800, background: "#f8fafc" }}>
                      <td colSpan={3}>Total terfilter</td>
                      <td style={{ textAlign: "right" }}>{formatRupiah(filteredTotal.actual)}</td>
                      <td style={{ textAlign: "right" }}>{formatRupiah(filteredTotal.invoice)}</td>
                      <td style={{ textAlign: "right" }}>{formatDifference(filteredTotal.diff)}</td>
                      <td colSpan={2}>
                        <div>Total keseluruhan: {formatDifference(summary.selisih)}</div>
                        {filteredTotal.diff !== summary.selisih && <div style={{ color: "var(--color-muted)", fontSize: 11 }}>Berbeda karena filter aktif</div>}
                      </td>
                    </tr>
                  </tfoot>
                )}
              </table>
            </div>
          </div>
        </>
      ) : null}

      {drawer && (
        <div
          role="presentation"
          onMouseDown={event => { if (event.target === event.currentTarget) setDrawer(null); }}
          style={{ position: "fixed", inset: 0, zIndex: 1000, background: "rgba(15,23,42,.28)", display: "flex", justifyContent: "flex-end" }}
        >
          <aside
            role="dialog"
            aria-modal="true"
            style={{ width: "min(560px, 92vw)", height: "100%", background: "white", boxShadow: "-12px 0 40px rgba(15,23,42,.18)", padding: 20, overflowY: "auto" }}
          >
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "start", gap: 12 }}>
              <div>
                <div style={{ fontSize: 12, color: "var(--color-muted)" }}>Sumber koreksi</div>
                <h2 style={{ margin: "4px 0", fontSize: 18 }}>{drawer.nama_item}</h2>
                <div style={{ color: "var(--color-muted)", fontSize: 12 }}>{drawer.satuan || "-"}</div>
              </div>
              <button type="button" className="btn btn-ghost" onClick={() => setDrawer(null)}>✕ Tutup</button>
            </div>
            <div style={{ display: "flex", gap: 8, margin: "18px 0" }}>
              {["Belanja", "Invoice", "PO"].map(tab => (
                <button
                  key={tab}
                  type="button"
                  className="btn btn-sm"
                  style={{ background: drawerTab === tab ? "#4f46e5" : "white", color: drawerTab === tab ? "white" : "var(--color-text)", border: "1px solid var(--color-border)" }}
                  onClick={() => setDrawerTab(tab)}
                >
                  {tab} ({(drawerSources[tab] || []).length})
                </button>
              ))}
            </div>
            <div style={{ display: "grid", gap: 10 }}>
              {(drawerSources[drawerTab] || []).length === 0 ? (
                <div style={{ color: "var(--color-muted)", padding: 20, border: "1px dashed var(--color-border)", borderRadius: 10 }}>Tidak ada sumber pada kategori ini.</div>
              ) : (drawerSources[drawerTab] || []).map((source, index) => (
                <div key={`${drawerTab}-${source.id}-${index}`} style={{ border: "1px solid var(--color-border)", borderRadius: 10, padding: 12 }}>
                  <div style={{ display: "flex", justifyContent: "space-between", gap: 8 }}>
                    <strong>{source.label}</strong>
                    {drawerTab === "Invoice" && source.id && <Link className="btn btn-ghost btn-sm" href={`/invoice/${source.id}`}>Edit Invoice</Link>}
                    {drawerTab === "PO" && source.id && <Link className="btn btn-ghost btn-sm" href={`/po/${source.id}`}>Edit PO</Link>}
                    {drawerTab === "Belanja" && source.id && <Link className="btn btn-ghost btn-sm" href={`/belanja/edit/${source.id}`}>Edit BLJ</Link>}
                  </div>
                  <div style={{ display: "grid", gridTemplateColumns: "repeat(2, minmax(0,1fr))", gap: 6, marginTop: 8, fontSize: 12 }}>
                    {source.tanggal && <div><span style={{ color: "var(--color-muted)" }}>Tanggal:</span> {formatDate(source.tanggal)}</div>}
                    {source.dapur && <div><span style={{ color: "var(--color-muted)" }}>Dapur:</span> {source.dapur}</div>}
                    {source.supplier && <div><span style={{ color: "var(--color-muted)" }}>Supplier:</span> {source.supplier}</div>}
                    {source.po && <div><span style={{ color: "var(--color-muted)" }}>PO:</span> {source.po}</div>}
                    {source.qty != null && <div><span style={{ color: "var(--color-muted)" }}>Qty:</span> {source.qty}</div>}
                    {source.harga_beli != null && <div><span style={{ color: "var(--color-muted)" }}>Harga beli:</span> {formatRupiah(source.harga_beli)}</div>}
                    {source.harga_satuan != null && <div><span style={{ color: "var(--color-muted)" }}>Harga satuan:</span> {formatRupiah(source.harga_satuan)}</div>}
                    {source.subtotal != null && <div><span style={{ color: "var(--color-muted)" }}>Subtotal:</span> {formatRupiah(source.subtotal)}</div>}
                  </div>
                </div>
              ))}
            </div>
          </aside>
        </div>
      )}
    </div>
  );
}

RingkasanMingguanBelanja.title = "Ringkasan Belanja Mingguan";
