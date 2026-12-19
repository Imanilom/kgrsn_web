import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import Layout from "@/components/Layout";
import { laporanApi, dapurApi } from "@/lib/api";

const formatRupiah = (v) => `Rp ${parseFloat(v || 0).toLocaleString("id-ID")}`;
const BULAN_FULL = ["", "Januari", "Februari", "Maret", "April", "Mei", "Juni",
  "Juli", "Agustus", "September", "Oktober", "November", "Desember"];

function Section({ roman, title, children, accentColor = "#6366f1" }) {
  return (
    <div style={{ borderBottom: "1px solid var(--color-border)" }}>
      <div style={{
        padding: "14px 22px", background: "#f8fafc",
        borderLeft: `4px solid ${accentColor}`,
      }}>
        <span style={{ fontSize: 10, fontWeight: 700, color: "var(--color-muted)", textTransform: "uppercase", letterSpacing: "0.06em" }}>
          {roman}. {title}
        </span>
      </div>
      <div style={{ padding: "0 22px" }}>{children}</div>
    </div>
  );
}

function LedgerRow({ label, value, color, italic, note }) {
  return (
    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "10px 0", borderBottom: "1px solid #f1f5f9" }}>
      <span style={{ fontSize: 13, color: italic ? "var(--color-muted)" : "var(--color-text)", fontStyle: italic ? "italic" : undefined }}>{label}</span>
      <div style={{ textAlign: "right" }}>
        <span style={{ fontSize: 13, fontWeight: 600, color: color || "var(--color-text)", fontVariantNumeric: "tabular-nums" }}>{value}</span>
        {note && <div style={{ fontSize: 11, color: "var(--color-muted)", marginTop: 2 }}>{note}</div>}
      </div>
    </div>
  );
}

export default function LabaRugiPage() {
  const now = new Date();
  const firstDay = new Date(now.getFullYear(), now.getMonth(), 1);
  const [startDate, setStartDate] = useState(firstDay.toISOString().split("T")[0]);
  const [endDate, setEndDate] = useState(now.toISOString().split("T")[0]);
  const [data, setData] = useState(null);
  const [dapurs, setDapurs] = useState([]);
  const [selectedDapurIds, setSelectedDapurIds] = useState([]);
  const [groupBy, setGroupBy] = useState("gabungan");
  const [customGroupText, setCustomGroupText] = useState("");
  const [selectedJenisInvoice, setSelectedJenisInvoice] = useState("");
  const [includeDraft, setIncludeDraft] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [periodStatus, setPeriodStatus] = useState(null);
  const [periodStatusMonth, setPeriodStatusMonth] = useState("");
  const [canMarkPeriod, setCanMarkPeriod] = useState(false);

  useEffect(() => {
    let active = true;
    dapurApi.list()
      .then(res => { if (active) setDapurs(res.data); })
      .catch(e => console.error(e));
    Promise.resolve().then(() => {
      if (!active) return;
      try {
        const user = JSON.parse(localStorage.getItem("user") || "null");
        setCanMarkPeriod(["admin", "super_admin", "finance"].includes(user?.role));
      } catch (e) {
        console.error("Gagal membaca hak akses pengguna", e);
      }
    });
    return () => { active = false; };
  }, []);

  const reportMonth = startDate.slice(0, 7) === endDate.slice(0, 7)
    ? startDate.slice(0, 7)
    : null;

  useEffect(() => {
    if (!reportMonth) return undefined;
    let active = true;
    laporanApi.periodStatus(reportMonth)
      .then(response => {
        if (active) {
          setPeriodStatus(response.data);
          setPeriodStatusMonth(reportMonth);
        }
      })
      .catch(requestError => {
        if (active) setError(requestError.response?.data?.detail || "Gagal memeriksa status laporan periode.");
      });
    return () => { active = false; };
  }, [reportMonth]);

  const effectivePeriodStatus = periodStatusMonth === reportMonth ? periodStatus : null;

  const markPeriodReported = async () => {
    if (!reportMonth || !window.confirm(`Tandai ${reportMonth} sebagai periode yang sudah dilaporkan? Ini hanya mencatat audit dan tidak mengunci data.`)) return;
    setError("");
    try {
      await laporanApi.markPeriodReported(reportMonth);
      const response = await laporanApi.periodStatus(reportMonth);
      setPeriodStatus(response.data);
      setPeriodStatusMonth(reportMonth);
    } catch (requestError) {
      setError(requestError.response?.data?.detail || "Gagal menandai periode laporan.");
    }
  };

  const customGroups = useMemo(() => customGroupText.split(";").map((group, index) => {
    const ids = group.split(",").map(value => Number(value.trim())).filter(Number.isInteger);
    return ids.length ? { label: `Kelompok ${index + 1}`, dapur_ids: ids } : null;
  }).filter(Boolean), [customGroupText]);

  const load = async () => {
    setLoading(true); setError("");
    try {
      const jenisInvoice = selectedJenisInvoice || undefined;
      const options = {
        dapur_ids: selectedDapurIds.join(","),
        group_by: groupBy,
        ...(groupBy === "kustom" ? { custom_groups: JSON.stringify(customGroups) } : {}),
      };
      const res = await laporanApi.labaRugi(startDate, endDate, undefined, jenisInvoice, includeDraft, options);
      const report = res.data.groups?.[0] || res.data;
      setData({
        ...report,
        kelompok_laporan: res.data.groups || [],
        total_kelompok: res.data.totals || null,
        biaya_global_tidak_dialokasikan: res.data.unallocated_operational_cost || 0,
      });
    } catch { setError("Gagal memuat laporan laba rugi"); }
    finally { setLoading(false); }
  };

  useEffect(() => {
    let active = true;
    const fetchReport = async () => {
      try {
        const res = await laporanApi.labaRugi(
          startDate,
          endDate,
          undefined,
          selectedJenisInvoice || undefined,
          includeDraft,
          {
            dapur_ids: selectedDapurIds.join(","),
            group_by: groupBy,
            ...(groupBy === "kustom" ? { custom_groups: JSON.stringify(customGroups) } : {}),
          },
        );
        if (active) {
          const report = res.data.groups?.[0] || res.data;
          setData({
            ...report,
            kelompok_laporan: res.data.groups || [],
            total_kelompok: res.data.totals || null,
            biaya_global_tidak_dialokasikan: res.data.unallocated_operational_cost || 0,
          });
          setError("");
        }
      } catch {
        if (active) setError("Gagal memuat laporan laba rugi");
      } finally {
        if (active) setLoading(false);
      }
    };
    fetchReport();
    return () => { active = false; };
  }, [startDate, endDate, selectedDapurIds, groupBy, customGroupText, customGroups, selectedJenisInvoice, includeDraft]);

  const isProfit = (data?.total_kelompok?.laba_bersih ?? data?.laba_bersih) >= 0;
  const selectedDapurName = selectedDapurIds.length
    ? dapurs.filter(d => selectedDapurIds.includes(String(d.id))).map(d => d.nama).join(", ")
    : "Semua Dapur";
  const jenisInvoiceLabel = selectedJenisInvoice === "bahan_baku"
    ? "Bahan Baku"
    : selectedJenisInvoice === "ops" ? "Operasional" : "Semua Jenis Invoice";

  return (
    <Layout title="Laporan Laba Rugi">
      <style>{`
        @keyframes fadeIn { from { opacity:0; transform:translateY(12px); } to { opacity:1; transform:none; } }
        .lr-animate { animation: fadeIn 0.3s ease; }
      `}</style>

      {/* Header */}
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", marginBottom: 24, flexWrap: "wrap", gap: 12 }}>
        <div>
          <h1 style={{ fontSize: 22, fontWeight: 800, margin: 0 }}>💹 Laporan Laba Rugi</h1>
          <p style={{ color: "var(--color-muted)", margin: "4px 0 0", fontSize: 13 }}>
            Pendapatan, HPP, biaya operasional, dan laba bersih per periode
          </p>
        </div>
        <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
          <select
            multiple
            aria-label="Pilih dapur"
            style={{
              padding: "8px 12px", border: "1.5px solid var(--color-border)", borderRadius: 8,
              fontFamily: "inherit", fontSize: 13.5, background: "white", cursor: "pointer", outline: "none",
              minWidth: 130, minHeight: 42,
            }}
            value={selectedDapurIds}
            onChange={e => {
              setLoading(true);
              setSelectedDapurIds(Array.from(e.target.selectedOptions, option => option.value));
            }}
          >
            {dapurs.map(d => <option key={d.id} value={d.id}>{d.nama}</option>)}
          </select>
          <select aria-label="Mode pengelompokan dapur" value={groupBy} onChange={e => setGroupBy(e.target.value)}>
            <option value="dapur">Per dapur</option>
            <option value="gabungan">Gabungan</option>
            <option value="kustom">Kelompok kustom</option>
          </select>
          {groupBy === "kustom" && (
            <input
              aria-label="Kelompok dapur kustom"
              placeholder="Contoh ID: 1,2;3"
              value={customGroupText}
              onChange={e => setCustomGroupText(e.target.value)}
            />
          )}
          <select
            aria-label="Filter jenis invoice"
            style={{
              padding: "8px 12px", border: "1.5px solid var(--color-border)", borderRadius: 8,
              fontFamily: "inherit", fontSize: 13.5, background: "white", cursor: "pointer", outline: "none"
            }}
            value={selectedJenisInvoice}
            onChange={e => { setLoading(true); setSelectedJenisInvoice(e.target.value); }}
          >
            <option value="">Semua Jenis Invoice</option>
            <option value="bahan_baku">Bahan Baku</option>
            <option value="ops">Operasional</option>
          </select>
          <label style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 12, color: "var(--color-text)" }}>
            <input
              type="checkbox"
              checked={includeDraft}
              onChange={e => { setLoading(true); setIncludeDraft(e.target.checked); }}
            />
            Sertakan draft
          </label>
          <div style={{ display: "flex", gap: 8, alignItems: "center", borderLeft: "1px solid var(--color-border)", paddingLeft: 8 }}>
            <input style={{
              padding: "8px 12px", border: "1.5px solid var(--color-border)", borderRadius: 8,
              fontFamily: "inherit", fontSize: 13.5, background: "white", cursor: "pointer",
            }} type="date" value={startDate} onChange={e => { setLoading(true); setStartDate(e.target.value); }} />
            <span style={{ color: "var(--color-muted)", fontSize: 13 }}>s/d</span>
            <input style={{
              padding: "8px 12px", border: "1.5px solid var(--color-border)", borderRadius: 8,
              fontFamily: "inherit", fontSize: 13.5, background: "white", cursor: "pointer",
            }} type="date" value={endDate} onChange={e => { setLoading(true); setEndDate(e.target.value); }} />
            <button className="btn btn-primary" onClick={load}>🔄 Tampilkan</button>
          </div>
        </div>
      </div>

      {error && <div className="alert alert-error" style={{ marginBottom: 16 }}>⚠️ {error}</div>}

      {loading && (
        <div style={{ textAlign: "center", padding: 80 }}>
          <div className="spinner" style={{ width: 28, height: 28, margin: "0 auto 12px" }} />
          <div style={{ fontSize: 13, color: "var(--color-muted)" }}>Memuat laporan...</div>
        </div>
      )}

      {data && !loading && (
        <div className="lr-animate" style={{ maxWidth: 680, margin: "0 auto" }}>
          {data.kelompok_laporan?.length > 1 && (
            <div style={{ overflowX: "auto", marginBottom: 16, background: "white", border: "1px solid var(--color-border)", borderRadius: 12, padding: 12 }}>
              <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12 }}>
                <thead><tr>{["Kelompok", "Pendapatan", "Modal", "Laba kotor", "Operasional", "Laba bersih"].map(label => <th key={label} style={{ textAlign: "right", padding: 8 }}>{label}</th>)}</tr></thead>
                <tbody>
                  {data.kelompok_laporan.map(group => (
                    <tr key={group.grup_label}>
                      <td style={{ padding: 8 }}>{group.grup_label}</td>
                      <td style={{ textAlign: "right", padding: 8 }}>{formatRupiah(group.pendapatan?.invoice_semua)}</td>
                      <td style={{ textAlign: "right", padding: 8 }}>{formatRupiah(group.harga_pokok_pembelian?.total)}</td>
                      <td style={{ textAlign: "right", padding: 8 }}>{formatRupiah(group.laba_kotor)}</td>
                      <td style={{ textAlign: "right", padding: 8 }}>{formatRupiah(group.biaya_operasional?.total)}</td>
                      <td style={{ textAlign: "right", padding: 8 }}>{formatRupiah(group.laba_bersih)}</td>
                    </tr>
                  ))}
                  {data.total_kelompok && (
                    <tr style={{ fontWeight: 800, borderTop: "2px solid var(--color-border)" }}>
                      <td style={{ padding: 8 }}>Total</td>
                      <td style={{ textAlign: "right", padding: 8 }}>{formatRupiah(data.total_kelompok.pendapatan)}</td>
                      <td style={{ textAlign: "right", padding: 8 }}>{formatRupiah(data.total_kelompok.modal)}</td>
                      <td style={{ textAlign: "right", padding: 8 }}>{formatRupiah(data.total_kelompok.laba_kotor)}</td>
                      <td style={{ textAlign: "right", padding: 8 }}>{formatRupiah(data.total_kelompok.biaya_operasional)}</td>
                      <td style={{ textAlign: "right", padding: 8 }}>{formatRupiah(data.total_kelompok.laba_bersih)}</td>
                    </tr>
                  )}
                </tbody>
              </table>
              {data.biaya_global_tidak_dialokasikan > 0 && (
                <div style={{ marginTop: 8, color: "var(--color-muted)", fontSize: 11 }}>
                  Biaya operasional tanpa dapur: {formatRupiah(data.biaya_global_tidak_dialokasikan)} ditampilkan terpisah dan dikurangkan satu kali pada total.
                </div>
              )}
            </div>
          )}

          {/* Header Card */}
          <div style={{
            borderRadius: 16, padding: "24px 28px", marginBottom: 20,
            background: "linear-gradient(135deg, #1e293b 0%, #334155 100%)",
            color: "white", display: "flex", justifyContent: "space-between", alignItems: "center",
          }}>
            <div>
              <div style={{ fontSize: 12, opacity: 0.6, textTransform: "uppercase", letterSpacing: "0.06em", marginBottom: 4 }}>Laporan Laba Rugi</div>
              <div style={{ fontSize: 20, fontWeight: 800 }}>{data.periode}</div>
              <div style={{ fontSize: 12, opacity: 0.65, marginTop: 4 }}>
                {data.grup_label || selectedDapurName} · {jenisInvoiceLabel}
              </div>
              {reportMonth && effectivePeriodStatus?.dilaporkan && (
                <div style={{ fontSize: 11, color: "#fecaca", marginTop: 5 }}>
                  Periode ini pernah ditandai dilaporkan pada {periodStatus.dilaporkan_pada || "waktu tidak diketahui"}.
                </div>
              )}
            </div>
            <div style={{ textAlign: "right" }}>
              <div style={{ fontSize: 11, opacity: 0.6, textTransform: "uppercase", marginBottom: 4 }}>Status</div>
              <div style={{
                padding: "4px 14px", borderRadius: 99, fontSize: 12, fontWeight: 800,
                background: isProfit ? "rgba(16,185,129,0.25)" : "rgba(239,68,68,0.25)",
                color: isProfit ? "#4ade80" : "#f87171",
                border: `1px solid ${isProfit ? "rgba(74,222,128,0.4)" : "rgba(248,113,113,0.4)"}`,
              }}>
                {isProfit ? "✅ Profit" : "❌ Rugi"}
              </div>
              {reportMonth && canMarkPeriod && !effectivePeriodStatus?.dilaporkan && (
                <button className="btn btn-ghost btn-sm" style={{ color: "white", marginTop: 8 }} onClick={markPeriodReported}>
                  Tandai bulan dilaporkan
                </button>
              )}
            </div>
          </div>

          {/* Ledger Body */}
          <div style={{ background: "white", borderRadius: 16, border: "1px solid var(--color-border)", overflow: "hidden", boxShadow: "0 2px 8px rgba(0,0,0,0.05)" }}>

            {/* I. Pendapatan */}
            <Section roman="I" title="Pendapatan" accentColor="#10b981">
              <LedgerRow
                label="Invoice terbayar"
                value={formatRupiah(data.pendapatan?.invoice_terbayar)}
                color="#059669"
                note="Nilai qty invoice × harga jual"
              />
              <LedgerRow
                label="Invoice belum terbayar"
                value={formatRupiah(data.pendapatan?.invoice_belum_terbayar)}
                color="#059669"
                note="Tetap dihitung sebagai pendapatan; bukan kas diterima"
              />
              <LedgerRow
                label="Total pendapatan"
                value={formatRupiah(data.pendapatan?.invoice_semua)}
                color="#047857"
                note={data.pendapatan?.catatan}
              />
              {data.jumlah_draft_dikecualikan > 0 && (
                <LedgerRow
                  label="Draft dikecualikan"
                  value={formatRupiah(data.pendapatan?.draft_dikecualikan)}
                  color="var(--color-muted)"
                  italic
                  note={`${data.jumlah_draft_dikecualikan} invoice draft; aktifkan toggle untuk menyertakan`}
                />
              )}
            </Section>

            {/* II. HPP */}
            <Section roman="II" title="Harga Pokok Pembelian (HPP)" accentColor="#ef4444">
              <LedgerRow
                label="Modal bahan baku dari invoice"
                value={formatRupiah(data.harga_pokok_pembelian?.total)}
                color="#dc2626"
                note={data.harga_pokok_pembelian?.catatan}
              />
              <LedgerRow
                label="Belanja aktual (nota)"
                value={formatRupiah(data.harga_pokok_pembelian?.total_belanja_aktual)}
                color="var(--color-muted)"
                note="Total BLJ aktual menurut tanggal nota; estimasi belum dikonfirmasi dikecualikan"
              />
            </Section>

            <Section roman="III" title="Selisih Modal Invoice vs Belanja Aktual" accentColor="#f97316">
              <LedgerRow
                label="Selisih periode terpilih"
                value={formatRupiah(data.harga_pokok_pembelian?.selisih_invoice_vs_belanja)}
                color="#c2410c"
                note="Invoice memakai tanggal invoice; belanja memakai tanggal nota."
              />
              <div style={{ overflowX: "auto", padding: "8px 0 16px" }}>
                <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12 }}>
                  <thead>
                    <tr style={{ textAlign: "left", borderBottom: "1px solid var(--color-border)" }}>
                      <th style={{ padding: 8 }}>Periode</th>
                      <th style={{ padding: 8 }}>Modal invoice</th>
                      <th style={{ padding: 8 }}>Belanja aktual</th>
                      <th style={{ padding: 8 }}>Selisih</th>
                      <th style={{ padding: 8 }}>Transfer belum jadi nota</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(data.pembelian_per_periode?.periode || []).map(period => (
                      <tr key={period.periode} style={{ borderBottom: "1px solid #f1f5f9" }}>
                        <td style={{ padding: 8 }}>{period.periode}</td>
                        <td style={{ padding: 8 }}>{formatRupiah(period.invoice_modal)}</td>
                        <td style={{ padding: 8 }}>{formatRupiah(period.belanja_aktual)}</td>
                        <td style={{ padding: 8, fontWeight: 700 }}>{formatRupiah(period.selisih)}</td>
                        <td style={{ padding: 8 }}>
                          {formatRupiah(period.transfer_belum_jadi_nota)}
                          {period.jumlah_transfer_belum_jadi_nota > 0 && (
                            <div>
                              <Link href="/rekonsiliasi-kas" style={{ color: "var(--color-primary)" }}>
                                {period.jumlah_transfer_belum_jadi_nota} mutasi · telusuri
                              </Link>
                            </div>
                          )}
                        </td>
                      </tr>
                    ))}
                    {(data.pembelian_per_periode?.periode || []).map(period => (
                      <tr key={`${period.periode}-details`}>
                        <td colSpan={5} style={{ padding: "0 8px 12px" }}>
                          <details>
                            <summary style={{ cursor: "pointer", color: "var(--color-primary)" }}>
                              Penyebab dan PO/transaksi ({period.periode})
                            </summary>
                            <div style={{ padding: "8px 0" }}>
                              {period.penyebab?.length ? period.penyebab.map(cause => (
                                <div key={cause.kode} style={{ marginBottom: 6 }}>
                                  {cause.label}: <strong>{formatRupiah(cause.nominal)}</strong>
                                  {cause.po_ids?.map(id => {
                                    const po = period.pos?.find(item => item.po_id === id);
                                    return <span key={id}> · <Link href={`/po/${id}`}>{po?.nomor_po || `PO-${id}`}</Link></span>;
                                  })}
                                  {cause.transaksi_ids?.map(id => {
                                    const transaction = period.transaksi?.find(item => item.id === id);
                                    return <span key={id}> · <Link href={`/belanja/${id}`}>{transaction?.nomor || `BLJ-${id}`}</Link></span>;
                                  })}
                                </div>
                              )) : <span>Tidak ada penyebab terdeteksi.</span>}
                              {period.pos?.map(po => (
                                <div key={`po-${po.po_id}`} style={{ marginTop: 6 }}>
                                  <Link href={`/po/${po.po_id}`}>{po.nomor_po || `PO-${po.po_id}`}</Link>
                                  {" — "}invoice {formatRupiah(po.invoice_modal)}, aktual teralokasi {formatRupiah(po.belanja_aktual_teralokasi)}, tambahan {formatRupiah(po.item_tambahan)}
                                </div>
                              ))}
                              {period.transaksi?.map(transaction => (
                                <div key={`transaction-${transaction.id}`} style={{ marginTop: 6 }}>
                                  <Link href={`/belanja/${transaction.id}`}>{transaction.nomor}</Link>
                                  {" — "}{formatRupiah(transaction.total)}
                                </div>
                              ))}
                            </div>
                          </details>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                <div style={{ fontSize: 11, color: "var(--color-muted)", marginTop: 8 }}>
                  Nilai penyebab dapat saling tumpang tindih dan bukan komponen yang dijumlahkan.
                </div>
              </div>
            </Section>

            {/* Subtotal: Laba Kotor */}
            <div style={{
              padding: "14px 22px", background: "linear-gradient(90deg, #eff6ff, #f0f9ff)",
              borderBottom: "1px solid #bfdbfe", display: "flex", justifyContent: "space-between", alignItems: "center",
            }}>
              <div>
                <div style={{ fontSize: 13, fontWeight: 800, color: "#1e40af" }}>LABA KOTOR</div>
                <div style={{ fontSize: 11, color: "#3b82f6", marginTop: 2 }}>Margin Kotor: {data.margin_kotor_persen}%</div>
              </div>
              <div style={{ fontSize: 20, fontWeight: 800, color: data.laba_kotor >= 0 ? "#1d4ed8" : "#dc2626" }}>
                {formatRupiah(data.laba_kotor)}
              </div>
            </div>

            {/* III. Biaya Operasional / Overhead */}
            <Section roman="IV" title="Biaya Operasional / Overhead" accentColor="#f59e0b">
              <LedgerRow
                label="Total Biaya Operasional"
                value={formatRupiah(data.biaya_operasional?.total)}
                color="#b45309"
                note={data.biaya_operasional?.catatan}
              />
              {data.biaya_operasional?.per_kategori && Object.keys(data.biaya_operasional.per_kategori).length > 0 ? (
                Object.entries(data.biaya_operasional.per_kategori).map(([kat, total]) => (
                  <LedgerRow
                    key={kat}
                    label={`  └ ${kat.charAt(0).toUpperCase() + kat.slice(1)}`}
                    value={formatRupiah(total)}
                    italic
                    color="var(--color-muted)"
                  />
                ))
              ) : null}
              {parseFloat(data.biaya_operasional?.total || 0) === 0 && data.overhead_mode !== "persen" && (
                <div style={{ padding: "8px 0 10px", fontSize: 12, color: "var(--color-muted)" }}>
                  💡 Belum ada data overhead.{" "}
                  <Link href="/overhead" style={{ color: "var(--color-primary)", fontWeight: 600 }}>Input Overhead →</Link>
                </div>
              )}
              {parseFloat(data.biaya_operasional?.total || 0) === 0 && data.overhead_mode === "persen" && (
                <div style={{ padding: "8px 0 10px", fontSize: 12, color: "var(--color-muted)" }}>
                  💡 {data.biaya_operasional?.catatan || "Biaya operasional untuk laporan terpisah diset 0."}
                </div>
              )}
              {parseFloat(data.biaya_operasional?.total || 0) > 0 && data.overhead_mode !== "persen" && (
                <div style={{ padding: "6px 0 8px" }}>
                  <Link href="/overhead" style={{ fontSize: 12, color: "var(--color-primary)", fontWeight: 600 }}>Kelola Overhead →</Link>
                </div>
              )}
            </Section>

            {/* V. Saldo Tertahan */}
            {data.saldo_tertahan && (
              <Section roman="V" title="Saldo Tertahan (Invoice Belum Dibayar Dapur)" accentColor="#8b5cf6">
                <LedgerRow
                  label="Invoice dikirim tapi belum dibayar dapur"
                  value={formatRupiah(data.saldo_tertahan?.total)}
                  color="#7c3aed"
                  note="Invoice unpaid; sudah termasuk dalam pendapatan, tetapi belum menjadi kas diterima"
                />
                {parseFloat(data.saldo_tertahan?.total || 0) === 0 && (
                  <div style={{ padding: "8px 0 10px", fontSize: 12, color: "#10b981" }}>✅ Semua invoice sudah dibayar</div>
                )}
              </Section>
            )}

            {/* Final: Laba Bersih */}
            <div style={{
              padding: "22px 28px",
              background: isProfit
                ? "linear-gradient(135deg, #052e16 0%, #14532d 100%)"
                : "linear-gradient(135deg, #450a0a 0%, #7f1d1d 100%)",
              color: "white",
            }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                <div>
                  <div style={{ fontSize: 11, opacity: 0.6, textTransform: "uppercase", letterSpacing: "0.06em", marginBottom: 4 }}>Hasil Akhir</div>
                  <div style={{ fontWeight: 800, fontSize: 17, textTransform: "uppercase", letterSpacing: "0.04em" }}>
                    {data.overhead_mode === "persen" ? "LABA BERSIH DAPUR" : "LABA BERSIH"}
                  </div>
                  <div style={{ fontSize: 12, opacity: 0.6, marginTop: 4 }}>Margin Bersih: {data.margin_bersih_persen}%</div>
                </div>
                <div style={{ fontSize: 30, fontWeight: 900, color: isProfit ? "#4ade80" : "#f87171" }}>
                  {data.laba_bersih >= 0 ? "+" : ""}{formatRupiah(data.laba_bersih)}
                </div>
              </div>
              
            </div>
          </div>

          {/* Disclaimer */}
          <div style={{ marginTop: 16, padding: "12px 16px", background: "#fffbeb", border: "1px solid #fde68a", borderRadius: 10, fontSize: 12, color: "#92400e" }}>
            ⚠️ <strong>Definisi:</strong> Pendapatan mencakup invoice paid dan unpaid non-cancelled; draft dikecualikan kecuali toggle diaktifkan. Modal memakai qty invoice × harga beli dan hanya PO bahan baku; biaya PO ops masuk biaya operasional. Selisih membandingkan semua nilai beli invoice dengan BLJ aktual, memakai tanggal masing-masing. Biaya PO ops dan OperasionalCost bisa tercatat sebagai kejadian yang sama dan perlu direview manual.
          </div>
        </div>
      )}
    </Layout>
  );
}
