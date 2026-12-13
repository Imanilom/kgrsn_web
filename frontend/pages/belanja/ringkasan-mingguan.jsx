import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { belanjaHarianApi, dapurApi } from "@/lib/api";
import { formatDate, formatRupiah } from "@/components/Layout";

function getMonthStart() {
  const today = new Date();
  return new Date(today.getFullYear(), today.getMonth(), 1).toISOString().slice(0, 10);
}

function formatDifference(value) {
  const number = Number(value || 0);
  const prefix = number > 0 ? "+" : "";
  return `${prefix}${formatRupiah(number)}`;
}

function CorrectionSources({ item }) {
  const sourceGroups = [
    { label: "Edit Invoice", sources: item.invoice_sources || [], href: id => `/invoice/${id}` },
    { label: "Edit PO", sources: item.po_sources || [], href: id => `/po/${id}` },
    { label: "Edit Harga Belanja", sources: item.belanja_sources || [], href: id => `/belanja/edit/${id}` },
  ].filter(group => group.sources.length > 0);

  if (sourceGroups.length === 0) return <span style={{ color: "var(--color-muted)" }}>Tidak ada sumber</span>;

  const renderSource = (source, href) => (
    <div key={source.id} style={{ padding: "6px 8px", border: "1px solid var(--color-border)", borderRadius: 6 }}>
      <Link href={href(source.id)} style={{ color: "var(--color-primary)", fontWeight: 700, textDecoration: "none" }}>
        {source.label}
      </Link>
      {source.tanggal && (
        <div style={{ fontSize: 11, color: "var(--color-muted)", marginTop: 3 }}>
          Tanggal: {formatDate(source.tanggal)}
        </div>
      )}
      {source.supplier && (
        <div style={{ fontSize: 11, color: "var(--color-muted)", marginTop: 2 }}>
          Supplier: {source.supplier}
        </div>
      )}
      {source.dapur && (
        <div style={{ fontSize: 11, color: "var(--color-muted)", marginTop: 2 }}>
          Dapur: {source.dapur}
        </div>
      )}
      {source.po && (
        <div style={{ fontSize: 11, color: "var(--color-muted)", marginTop: 2 }}>
          PO: {source.po}
        </div>
      )}
    </div>
  );

  return (
    <details>
      <summary style={{ cursor: "pointer", color: "var(--color-primary)", fontWeight: 700 }}>Buka sumber koreksi</summary>
      <div style={{ marginTop: 8, display: "flex", flexDirection: "column", gap: 8, minWidth: 190 }}>
        {sourceGroups.map(group => (
          <div key={group.label}>
            <div style={{ fontSize: 11, color: "var(--color-muted)", fontWeight: 700, marginBottom: 3 }}>{group.label}</div>
            <div style={{ display: "flex", flexWrap: "wrap", gap: 4 }}>
              {group.sources.map(source => renderSource(source, group.href))}
            </div>
          </div>
        ))}
      </div>
    </details>
  );
}

export default function RingkasanMingguanBelanja() {
  const [dapur, setDapur] = useState([]);
  const [filter, setFilter] = useState({
    dapur_id: "",
    tanggal_dari: getMonthStart(),
    tanggal_sampai: new Date().toISOString().slice(0, 10),
  });
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    dapurApi.list({ is_active: true })
      .then(response => setDapur(response.data || []))
      .catch(() => setError("Gagal memuat daftar dapur"));
  }, []);

  const load = useCallback(async () => {
    if (!filter.tanggal_dari || !filter.tanggal_sampai) return;
    setLoading(true);
    setError("");
    try {
      const params = {
        tanggal_dari: filter.tanggal_dari,
        tanggal_sampai: filter.tanggal_sampai,
      };
      if (filter.dapur_id) params.dapur_id = filter.dapur_id;
      const response = await belanjaHarianApi.weeklySummary(params);
      setData(response.data);
    } catch (err) {
      setData(null);
      setError(err.response?.data?.detail || "Gagal memuat ringkasan mingguan");
    } finally {
      setLoading(false);
    }
  }, [filter]);

  useEffect(() => {
    const timer = setTimeout(load, 0);
    return () => clearTimeout(timer);
  }, [load]);

  const updateFilter = (field, value) => {
    setFilter(current => ({ ...current, [field]: value }));
  };

  const summary = data?.summary || {};

  return (
    <div>
      <div className="page-header">
        <div>
          <h1 className="page-title">📊 Ringkasan Belanja Mingguan</h1>
          <p className="page-subtitle">Bandingkan belanja aktual dengan modal invoice per minggu dan item</p>
        </div>
      </div>

      {error && <div className="alert alert-error" style={{ marginBottom: 16 }}>{error}</div>}

      <div className="card" style={{ marginBottom: 20 }}>
        <div className="filter-bar" style={{ flexWrap: "wrap", gap: 10 }}>
          <select
            className="form-control"
            style={{ width: 210 }}
            value={filter.dapur_id}
            onChange={event => updateFilter("dapur_id", event.target.value)}
          >
            <option value="">Semua Dapur</option>
            {dapur.map(item => <option key={item.id} value={item.id}>{item.nama}</option>)}
          </select>
          <label style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 12, color: "var(--color-muted)" }}>
            Dari
            <input type="date" className="form-control" value={filter.tanggal_dari} onChange={event => updateFilter("tanggal_dari", event.target.value)} />
          </label>
          <label style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 12, color: "var(--color-muted)" }}>
            S/d
            <input type="date" className="form-control" value={filter.tanggal_sampai} onChange={event => updateFilter("tanggal_sampai", event.target.value)} />
          </label>
          <button className="btn btn-primary" onClick={load} disabled={loading}>
            {loading ? "Memuat..." : "Tampilkan"}
          </button>
        </div>
      </div>

      {data && (
        <>
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(180px, 1fr))", gap: 16, marginBottom: 20 }}>
            {[
              { label: "Belanja Aktual", value: formatRupiah(summary.belanja_aktual), accent: "#3b82f6" },
              { label: "Modal Invoice", value: formatRupiah(summary.modal_invoice), accent: "#8b5cf6" },
              { label: "Selisih", value: formatDifference(summary.selisih), accent: summary.selisih > 0 ? "#ef4444" : "#10b981" },
            ].map(card => (
              <div key={card.label} className="card" style={{ padding: 16, borderTop: `3px solid ${card.accent}` }}>
                <div style={{ color: "var(--color-muted)", fontSize: 12, marginBottom: 6 }}>{card.label}</div>
                <div style={{ fontWeight: 800, fontSize: 18 }}>{card.value}</div>
              </div>
            ))}
          </div>

          <div className="card" style={{ marginBottom: 20 }}>
            <div className="card-header">
              <div className="card-title">Ringkasan per Minggu</div>
              <div style={{ color: "var(--color-muted)", fontSize: 12 }}>
                {formatDate(data.tanggal_dari)} s/d {formatDate(data.tanggal_sampai)}
              </div>
            </div>
            <div className="table-wrapper">
              <table>
                <thead>
                  <tr>
                    <th>Minggu</th>
                    <th style={{ textAlign: "right" }}>Belanja Aktual</th>
                    <th style={{ textAlign: "right" }}>Modal Invoice</th>
                    <th style={{ textAlign: "right" }}>Selisih</th>
                  </tr>
                </thead>
                <tbody>
                  {data.weeks.map(row => (
                    <tr key={row.tanggal_mulai}>
                      <td>{formatDate(row.tanggal_mulai)} - {formatDate(row.tanggal_selesai)}</td>
                      <td style={{ textAlign: "right" }} className="rupiah">{formatRupiah(row.belanja_aktual)}</td>
                      <td style={{ textAlign: "right" }} className="rupiah">{formatRupiah(row.modal_invoice)}</td>
                      <td style={{ textAlign: "right", color: row.selisih > 0 ? "#b91c1c" : "#047857", fontWeight: 700 }} className="rupiah">
                        {formatDifference(row.selisih)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>

          <div className="card">
            <div className="card-header">
              <div className="card-title">Selisih per Item</div>
              <div style={{ color: "var(--color-muted)", fontSize: 12 }}>Positif = belanja aktual lebih besar dari modal invoice</div>
            </div>
            <div className="table-wrapper">
              <table>
                <thead>
                  <tr>
                    <th>Item</th>
                    <th>Satuan</th>
                    <th style={{ textAlign: "right" }}>Belanja Aktual</th>
                    <th style={{ textAlign: "right" }}>Modal Invoice</th>
                    <th style={{ textAlign: "right" }}>Selisih</th>
                    <th>Aksi Koreksi</th>
                  </tr>
                </thead>
                <tbody>
                  {data.items.map((item, index) => (
                    <tr key={`${item.nama_item}-${item.satuan}-${index}`}>
                      <td style={{ fontWeight: 700 }}>{item.nama_item}</td>
                      <td>{item.satuan || "-"}</td>
                      <td style={{ textAlign: "right" }} className="rupiah">{formatRupiah(item.belanja_aktual)}</td>
                      <td style={{ textAlign: "right" }} className="rupiah">{formatRupiah(item.modal_invoice)}</td>
                      <td style={{ textAlign: "right", color: item.selisih > 0 ? "#b91c1c" : item.selisih < 0 ? "#047857" : "#64748b", fontWeight: 700 }} className="rupiah">
                        {formatDifference(item.selisih)}
                      </td>
                      <td><CorrectionSources item={item} /></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </>
      )}
    </div>
  );
}

RingkasanMingguanBelanja.title = "Ringkasan Belanja Mingguan";
