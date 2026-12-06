import { useState, useEffect, useCallback, useRef } from "react";
import { hargaApi, poApi, dapurApi, jadwalPMApi, trenHargaApi, configApi, analitikDapurApi, supplierApi, getApiErrorMessage } from "@/lib/api";
import { formatRupiah } from "@/components/Layout";
import SupplierPicker from "@/components/SupplierPicker";
import { useRouter } from "next/router";
import Link from "next/link";

const KATEGORI_TAB = [
  { value: "", label: "Semua" },
  { value: "perishable", label: "🥦 Perishable" },
  { value: "groceries", label: "🛒 Groceries" },
];

const TREND_CONFIG = {
  naik: { color: "#dc2626", bg: "rgba(239,68,68,0.09)", arah: "↑", label: "Naik" },
  turun: { color: "#059669", bg: "rgba(16,185,129,0.09)", arah: "↓", label: "Turun" },
  stabil: { color: "#6366f1", bg: "rgba(99,102,241,0.09)", arah: "→", label: "Stabil" },
};

const HET_STATUS_CONFIG = {
  aman: { color: "#059669", label: "Aman" },
  mendekati: { color: "#b45309", label: "⚠️ Mendekati HET" },
  melebihi: { color: "#dc2626", label: "🚫 Melebihi HET" },
  tidak_ada_het: { color: "#6b7280", label: "HET N/A" },
};

function TrendBadge({ tren, pct, size = "sm" }) {
  if (!tren) return null;
  const cfg = TREND_CONFIG[tren] || TREND_CONFIG.stabil;
  const fs = size === "sm" ? 10 : 12;
  return (
    <span style={{
      display: "inline-flex", alignItems: "center", gap: 2,
      padding: size === "sm" ? "2px 7px" : "3px 10px",
      borderRadius: 99, fontSize: fs, fontWeight: 700,
      background: cfg.bg, color: cfg.color,
    }}>
      {cfg.arah} {cfg.label}{pct ? ` ${Math.abs(pct)}%` : ""}
    </span>
  );
}

function Sparkline({ data = [], color = "#6366f1" }) {
  if (!data || data.length < 2) return null;
  const min = Math.min(...data);
  const max = Math.max(...data);
  const range = max - min || 1;
  const W = 54, H = 20;
  const pts = data.map((v, i) => {
    const x = (i / (data.length - 1)) * W;
    const y = H - ((v - min) / range) * (H - 2) - 1;
    return `${x},${y}`;
  }).join(" ");
  return (
    <svg width={W} height={H} style={{ display: "block" }}>
      <polyline points={pts} fill="none" stroke={color} strokeWidth={1.5} strokeLinejoin="round" />
    </svg>
  );
}

// ── Panel Detail Tren (slide-in dari kanan) ───────────────────────────────────
function TrenPanel({ nama, onClose }) {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    if (!nama) return;
    setLoading(true);
    trenHargaApi.detail(nama)
      .then(r => setData(r.data))
      .catch(() => setData(null))
      .finally(() => setLoading(false));
  }, [nama]);

  const fr = (v) => v != null ? `Rp ${parseFloat(v).toLocaleString("id-ID")}` : "—";

  return (
    <div style={{
      position: "fixed", top: 0, right: 0, bottom: 0, width: 380,
      background: "white", boxShadow: "-4px 0 24px rgba(0,0,0,0.14)",
      zIndex: 900, display: "flex", flexDirection: "column",
      animation: "slideRight 0.22s ease",
    }}>
      <style>{`@keyframes slideRight { from { transform:translateX(100%) } to { transform:none } }`}</style>
      <div style={{ padding: "18px 20px", borderBottom: "1px solid var(--color-border)", display: "flex", justifyContent: "space-between", alignItems: "center", background: "#f8fafc" }}>
        <div>
          <div style={{ fontWeight: 800, fontSize: 15, textTransform: "capitalize" }}>{nama}</div>
          <div style={{ fontSize: 12, color: "var(--color-muted)", marginTop: 2 }}>Analisis Tren Harga Pembelian</div>
        </div>
        <button onClick={onClose} style={{ background: "none", border: "none", cursor: "pointer", fontSize: 20, color: "var(--color-muted)" }}>✕</button>
      </div>

      <div style={{ flex: 1, overflowY: "auto", padding: 20 }}>
        {loading ? (
          <div style={{ textAlign: "center", padding: 60, color: "var(--color-muted)" }}>
            <div className="spinner" style={{ width: 24, height: 24, margin: "0 auto 10px" }} />
            <div>Menganalisis data harga...</div>
          </div>
        ) : !data || data.status === "tidak_ada_data" ? (
          <div style={{ textAlign: "center", padding: 40, color: "var(--color-muted)" }}>
            <div style={{ fontSize: 32, marginBottom: 8 }}>📊</div>
            <div style={{ fontWeight: 600 }}>Belum ada data histori</div>
            <div style={{ fontSize: 13, marginTop: 4 }}>Item ini belum ada di database tren harga</div>
          </div>
        ) : (
          <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
            {/* KPI Row */}
            <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10 }}>
              {[
                { label: "Harga Terakhir", value: fr(data.harga_terakhir), color: "var(--color-primary)" },
                { label: "Rata-rata", value: fr(data.statistik?.mean), color: "#374151" },
                { label: "Forecast Minggu Ini", value: fr(data.forecast?.minggu_depan), color: "#059669" },
                { label: "Forecast Bulan Depan", value: fr(data.forecast?.bulan_depan), color: "#b45309" },
              ].map(k => (
                <div key={k.label} style={{ background: "#f8fafc", borderRadius: 10, padding: "10px 12px", border: "1px solid var(--color-border)" }}>
                  <div style={{ fontSize: 10, color: "var(--color-muted)", fontWeight: 700, textTransform: "uppercase", marginBottom: 4 }}>{k.label}</div>
                  <div style={{ fontWeight: 800, color: k.color, fontSize: 14 }}>{k.value}</div>
                </div>
              ))}
            </div>

            {/* Trend & Skor */}
            <div style={{ display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap" }}>
              <TrendBadge tren={data.trend?.status} pct={data.trend?.pct_change} size="md" />
              <span style={{
                padding: "3px 12px", borderRadius: 99, fontSize: 12, fontWeight: 800,
                background: data.skor >= 70 ? "rgba(16,185,129,0.1)" : data.skor >= 50 ? "rgba(245,158,11,0.1)" : "rgba(239,68,68,0.1)",
                color: data.skor >= 70 ? "#059669" : data.skor >= 50 ? "#b45309" : "#dc2626",
              }}>
                Skor: {data.skor}/100
              </span>
            </div>

            {/* Sparkline Chart */}
            {data.harga_list?.length >= 3 && (
              <div style={{ background: "#f8fafc", borderRadius: 12, padding: "14px 16px", border: "1px solid var(--color-border)" }}>
                <div style={{ fontSize: 11, fontWeight: 700, color: "var(--color-muted)", textTransform: "uppercase", marginBottom: 8 }}>
                  Histori Harga Beli ({data.n_data} transaksi)
                </div>
                <div style={{ display: "flex", gap: 4, alignItems: "flex-end", height: 60 }}>
                  {(() => {
                    const prices = data.harga_list;
                    const min = Math.min(...prices), max = Math.max(...prices);
                    const range = max - min || 1;
                    return prices.slice(-20).map((p, i) => {
                      const h = Math.max(3, ((p - min) / range) * 50);
                      const isCur = i === Math.min(19, prices.slice(-20).length - 1);
                      return (
                        <div key={i} title={`Rp ${p.toLocaleString("id-ID")}`} style={{
                          flex: 1, height: h, background: isCur ? "#6366f1" : "rgba(99,102,241,0.3)",
                          borderRadius: "2px 2px 0 0", alignSelf: "flex-end",
                          cursor: "default", transition: "background 0.15s",
                        }} />
                      );
                    });
                  })()}
                </div>
                <div style={{ display: "flex", justifyContent: "space-between", fontSize: 10, color: "var(--color-muted)", marginTop: 4 }}>
                  <span>Min: {fr(data.statistik?.min)}</span>
                  <span>Max: {fr(data.statistik?.max)}</span>
                </div>
              </div>
            )}

            {/* HET */}
            {data.het_info && (
              <div style={{ background: data.harga_result?.status_het === "aman" ? "rgba(16,185,129,0.06)" : "rgba(245,158,11,0.06)", borderRadius: 10, padding: 14, border: "1px solid var(--color-border)" }}>
                <div style={{ fontSize: 11, fontWeight: 700, color: "var(--color-muted)", textTransform: "uppercase", marginBottom: 8 }}>HET Kepokmas Kab. Cirebon</div>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 6 }}>
                  <span style={{ fontSize: 13 }}>{data.het_info.nama_kepokmas || "Tidak ditemukan"}</span>
                  <span style={{ fontWeight: 700, fontSize: 14 }}>{fr(data.het_info.het)}</span>
                </div>
                {data.het_info.match_score && (
                  <div style={{ fontSize: 11, color: "var(--color-muted)" }}>Akurasi match: {data.het_info.match_score}%</div>
                )}
                <div style={{ marginTop: 8 }}>
                  <div style={{ fontSize: 11, color: "var(--color-muted)", marginBottom: 4 }}>Rekomendasi Harga Jual</div>
                  <div style={{ display: "flex", justifyContent: "space-between" }}>
                    <span style={{ fontWeight: 800, fontSize: 16, color: HET_STATUS_CONFIG[data.harga_result?.status_het]?.color || "#374151" }}>
                      {fr(data.harga_result?.harga_jual)}
                    </span>
                    <span style={{ fontSize: 12, color: "var(--color-muted)" }}>
                      Margin: {data.harga_result?.margin_aktual}%
                    </span>
                  </div>
                  <div style={{ fontSize: 11, fontWeight: 600, color: HET_STATUS_CONFIG[data.harga_result?.status_het]?.color, marginTop: 3 }}>
                    {HET_STATUS_CONFIG[data.harga_result?.status_het]?.label}
                  </div>
                </div>
              </div>
            )}

            {/* Statistik */}
            <div style={{ background: "#f8fafc", borderRadius: 10, padding: "12px 14px", border: "1px solid var(--color-border)" }}>
              <div style={{ fontSize: 11, fontWeight: 700, color: "var(--color-muted)", textTransform: "uppercase", marginBottom: 10 }}>Statistik Harga</div>
              <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: "6px 16px", fontSize: 12 }}>
                {[
                  ["Rata-rata", fr(data.statistik?.mean)],
                  ["Median", fr(data.statistik?.median)],
                  ["Min", fr(data.statistik?.min)],
                  ["Max", fr(data.statistik?.max)],
                  ["Std Deviasi", fr(data.statistik?.std)],
                  ["Volatilitas (CV)", `${data.statistik?.cv}%`],
                ].map(([l, v]) => (
                  <div key={l} style={{ display: "flex", justifyContent: "space-between", borderBottom: "1px solid #f1f5f9", paddingBottom: 4 }}>
                    <span style={{ color: "var(--color-muted)" }}>{l}</span>
                    <span style={{ fontWeight: 600 }}>{v}</span>
                  </div>
                ))}
              </div>
            </div>

            {/* Forecast detail */}
            {data.forecast?.metode && (
              <div style={{ fontSize: 11, color: "var(--color-muted)", textAlign: "center", padding: "8px 0" }}>
                Forecast menggunakan metode: <strong>{data.forecast.metode.replace(/_/g, " ")}</strong>
                {data.forecast.ci_lower && ` (CI: ${fr(data.forecast.ci_lower)} – ${fr(data.forecast.ci_upper)})`}
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
}

// ── Pagu Widget ───────────────────────────────────────────────────────────────
function PaguWidget({ pagu, budgetBreakdown, plannedSpend = 0 }) {
  if (!pagu) return null;
  const {
    jadwal_ada, pagu_harian, terpakai_harian, sisa_pagu_harian, over_harian,
    limit_mingguan, terpakai_mingguan, sisa_limit_mingguan, over_mingguan,
    minggu_dari, minggu_sampai, jumlah_pm_kecil, jumlah_pm_besar, pagu_kecil, pagu_besar,
    jumlah_pm, jenis_porsi
  } = pagu;

  if (!jadwal_ada) {
    return (
      <div className="alert alert-error" style={{ marginBottom: 16 }}>
        ⚠️ Jadwal PM belum diisi untuk tanggal ini. Hubungi admin untuk mengisi jumlah penerima manfaat.
      </div>
    );
  }

  const pctH = Math.min((Number(terpakai_harian) / Number(pagu_harian)) * 100, 100);
  const pctW = limit_mingguan > 0 ? Math.min((Number(terpakai_mingguan) / Number(limit_mingguan)) * 100, 100) : 0;
  const projectedWeeklyBalance = Number(sisa_limit_mingguan) - Number(plannedSpend || 0);
  const colorH = over_harian ? "#ef4444" : pctH >= 80 ? "#f59e0b" : "#22c55e";
  const colorW = over_mingguan ? "#ef4444" : pctW >= 80 ? "#f59e0b" : "#22c55e";

  return (
    <div className="card" style={{ marginBottom: 20, borderLeft: `4px solid ${over_mingguan ? "#ef4444" : over_harian ? "#f59e0b" : "var(--color-primary)"}` }}>
      <div style={{ display: "flex", gap: 32, flexWrap: "wrap" }}>
        <div style={{ flex: 1, minWidth: 220 }}>
          <div style={{ fontSize: 12, color: "var(--color-muted)", marginBottom: 4, fontWeight: 600, textTransform: "uppercase", letterSpacing: "0.05em" }}>
            Pagu Harian {jumlah_pm_kecil + jumlah_pm_besar > 0 ? (
              <span>({jumlah_pm_kecil} Kecil, {jumlah_pm_besar} Besar)</span>
            ) : (
              <span>{jumlah_pm} PM ({jenis_porsi})</span>
            )}
          </div>
          <div style={{ display: "flex", justifyContent: "space-between", marginBottom: 4 }}>
            <span style={{ fontWeight: 700, fontSize: 16, color: over_harian ? "#ef4444" : "inherit" }}>
              Sisa: {formatRupiah(sisa_pagu_harian)}
            </span>
            <span style={{ fontSize: 12, color: "var(--color-muted)" }}>dari {formatRupiah(pagu_harian)}</span>
          </div>
          <div style={{ background: "#e2e8f0", borderRadius: 4, height: 8 }}>
            <div style={{ width: `${pctH}%`, height: "100%", background: colorH, borderRadius: 4, transition: "width 0.3s" }} />
          </div>
          {budgetBreakdown && (
            <div style={{ fontSize: 11, color: "var(--color-muted)", marginTop: 5 }}>
              Pagu PM: kecil {formatRupiah(budgetBreakdown.budget_kecil)} · besar {formatRupiah(budgetBreakdown.budget_besar)}
            </div>
          )}
          {over_harian && <div style={{ fontSize: 11, color: "#ef4444", marginTop: 2 }}>⚠️ Pagu harian terlampaui. Masih diperbolehkan selama limit mingguan mencukupi.</div>}
        </div>
        <div style={{ flex: 1, minWidth: 220 }}>
          <div style={{ fontSize: 12, color: "var(--color-muted)", marginBottom: 4, fontWeight: 600, textTransform: "uppercase", letterSpacing: "0.05em" }}>
            Limit Minggu ({minggu_dari && new Date(minggu_dari + "T00:00").toLocaleDateString("id-ID", { day: "numeric", month: "short" })} – {minggu_sampai && new Date(minggu_sampai + "T00:00").toLocaleDateString("id-ID", { day: "numeric", month: "short" })})
          </div>
          <div style={{ display: "flex", justifyContent: "space-between", marginBottom: 4 }}>
            <span style={{ fontWeight: 700, fontSize: 16, color: over_mingguan ? "#ef4444" : "inherit" }}>
              Sisa: {formatRupiah(sisa_limit_mingguan)}
            </span>
            <span style={{ fontSize: 12, color: "var(--color-muted)" }}>dari {formatRupiah(limit_mingguan)}</span>
          </div>
          <div style={{ background: "#e2e8f0", borderRadius: 4, height: 8 }}>
            <div style={{ width: `${pctW}%`, height: "100%", background: colorW, borderRadius: 4, transition: "width 0.3s" }} />
          </div>
          <div style={{ fontSize: 12, marginTop: 5, color: projectedWeeklyBalance < 0 ? "#ef4444" : "var(--color-muted)" }}>
            Sisa setelah PO ini: <strong>{formatRupiah(projectedWeeklyBalance)}</strong>
          </div>
          {over_mingguan && <div style={{ fontSize: 11, color: "#ef4444", marginTop: 2 }}>⚠️ Limit mingguan terlampaui (Soft Warning).</div>}
        </div>
      </div>
    </div>
  );
}

function getUnitConversion(satuan) {
  const unit = (satuan || "").trim().toLowerCase();
  if (["kg", "kilogram", "kilograms"].includes(unit)) return { key: "weight", toBase: 1 };
  if (["g", "gr", "gram", "grams"].includes(unit)) return { key: "weight", toBase: 0.001 };
  if (["ons", "hg"].includes(unit)) return { key: "weight", toBase: 0.1 };
  return { key: unit, toBase: 1 };
}

function isRawChickenItem(item) {
  const name = (item.nama_item || "").toLowerCase();
  return /\b(ayam|chicken)\b/.test(name) && !/telur|nugget|sosis|bakso|kaldu|abon|olahan/.test(name);
}

function chickenPortionKgPerPm(namaItem) {
  const name = namaItem.toLowerCase();
  if (/fillet|boneless|dada/.test(name)) return 0.08;
  if (/potong|karkas|utuh|broiler/.test(name)) return 0.12;
  return 0.1;
}

// ── Main Page ─────────────────────────────────────────────────────────────────
export default function CreatePO() {
  const router = useRouter();
  const [user, setUser] = useState(null);
  const [isAdmin, setIsAdmin] = useState(false);
  const [margin, setMargin] = useState(15); // default 15%
  const [dapurList, setDapurList] = useState([]);
  const [catalog, setCatalog] = useState([]);
  const [supplierList, setSupplierList] = useState([]);
  const [supplierRecommendations, setSupplierRecommendations] = useState({});
  const [loadingSupplierRecommendations, setLoadingSupplierRecommendations] = useState(false);
  const [search, setSearch] = useState("");
  const [kategoriFilter, setKategoriFilter] = useState("");
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [paguInfo, setPaguInfo] = useState(null);
  const [budgetBreakdown, setBudgetBreakdown] = useState(null);
  const [paguContext, setPaguContext] = useState(null);
  const [loadingPagu, setLoadingPagu] = useState(false);
  const [aiLoading, setAiLoading] = useState(false);
  const [aiSummary, setAiSummary] = useState(null);

  // Manual item state
  const [manualItem, setManualItem] = useState({
    nama_item: "",
    satuan: "pcs",
    qty: "",
    harga_satuan: "",
    harga_jual: "",
    supplier_id: null,
    supplier_name: "",
  });
  const [bulkSupplierId, setBulkSupplierId] = useState(null);

  // Tren harga state
  const [trenData, setTrenData] = useState({});   // { nama_item: mini_result }
  const [loadingTren, setLoadingTren] = useState(false);
  const [selectedTren, setSelectedTren] = useState(null);  // nama item yang dipilih untuk panel detail
  const trenFetchedRef = useRef(false);

  // Benchmark usage QTY
  const [benchmarks, setBenchmarks] = useState({});
  const benchmarkFetchedRef = useRef(false);
  const autoRecommendationKeyRef = useRef("");
  const recommendationRequestRef = useRef(0);
  const supplierRecommendationRequestRef = useRef(0);

  const [form, setForm] = useState({
    nomor_po: "",
    dapur_id: "",
    tanggal_po: new Date().toISOString().slice(0, 10),
    tanggal_kirim: "",
    catatan: "",
    jenis_po: "bahan_baku",
  });

  const [cart, setCart] = useState({});
  const recommendationContextRef = useRef("");
  recommendationContextRef.current = `${form.dapur_id}|${form.tanggal_po}|${form.jenis_po}`;
  const supplierRecommendationContextRef = useRef("");
  supplierRecommendationContextRef.current = `${form.dapur_id}|${form.tanggal_po}`;
  const canSelectSupplier = ["super_admin", "admin", "admin_koperasi", "finance", "akuntan"].includes(user?.role);
  const canCreateSupplier = ["super_admin", "admin", "admin_koperasi", "finance"].includes(user?.role);

  // Load user & catalog
  useEffect(() => {
    const init = async () => {
      try {
        let u = null;
        try { u = JSON.parse(localStorage.getItem("user")); setUser(u); setIsAdmin(["super_admin", "admin", "admin_koperasi"].includes(u?.role)); } catch { }
        if (["super_admin", "admin", "admin_koperasi", "finance", "akuntan"].includes(u?.role)) {
          supplierApi.list({ is_active: true })
            .then(r => setSupplierList(r.data))
            .catch(err => setError(getApiErrorMessage(err, "Gagal memuat daftar supplier")));
        }
        if (!u || !["operator", "akuntan"].includes(u.role)) {
          const dRes = await dapurApi.list({ is_active: true });
          setDapurList(dRes.data);
        } else if (u?.dapur_id) {
          setForm(prev => ({ ...prev, dapur_id: u.dapur_id.toString() }));
        }
        const pRes = await hargaApi.current();
        setCatalog(pRes.data);
      } catch { setError("Gagal memuat data awal"); }
      finally { setLoading(false); }
    };
    init();
    configApi.getMargin().then(m => setMargin(m)).catch(() => {});
  }, []);

  useEffect(() => {
    if (!form.dapur_id || !form.tanggal_po || catalog.length === 0) {
      setSupplierRecommendations({});
      return;
    }

    const requestId = ++supplierRecommendationRequestRef.current;
    const requestContext = `${form.dapur_id}|${form.tanggal_po}`;
    setLoadingSupplierRecommendations(true);
    poApi.supplierRecommendations({
      dapur_id: Number(form.dapur_id),
      tanggal_po: form.tanggal_po,
    }).then(response => {
      if (
        requestId !== supplierRecommendationRequestRef.current ||
        requestContext !== supplierRecommendationContextRef.current
      ) return;

      const byItemId = Object.fromEntries(
        (response.data.recommendations || []).map(item => [String(item.item_id), item])
      );
      setSupplierRecommendations(byItemId);
      setCart(current => {
        const updated = { ...current };
        Object.entries(current).forEach(([key, item]) => {
          if (item.item_id == null) return;
          if (
            item.supplier_user_modified &&
            item.supplier_context === String(form.dapur_id)
          ) return;
          const recommendation = byItemId[String(item.item_id)];
          updated[key] = {
            ...item,
            supplier_id: recommendation?.supplier_id ?? null,
            supplier_name: recommendation?.supplier_nama ?? "",
            supplier_source: recommendation?.source ?? "",
            supplier_history_date: recommendation?.tanggal_belanja ?? null,
            supplier_user_modified: false,
            supplier_context: String(form.dapur_id),
          };
        });
        return updated;
      });
    }).catch(err => {
      if (requestId === supplierRecommendationRequestRef.current) {
        setError(getApiErrorMessage(err, "Gagal memuat rekomendasi supplier dari histori transaksi"));
      }
    }).finally(() => {
      if (requestId === supplierRecommendationRequestRef.current) {
        setLoadingSupplierRecommendations(false);
      }
    });
  }, [catalog.length, form.dapur_id, form.tanggal_po]);

  // Load tren batch setelah katalog dimuat
  useEffect(() => {
    if (catalog.length === 0 || trenFetchedRef.current) return;
    trenFetchedRef.current = true;

    const names = [...new Set(
      catalog
        .filter(h => h?.item?.nama_item)
        .map(h => h.item.nama_item.toLowerCase())
    )];
    if (names.length === 0) return;

    const chunks = [];
    for (let i = 0; i < names.length; i += 100) {
      chunks.push(names.slice(i, i + 100));
    }

    setLoadingTren(true);
    Promise.allSettled(chunks.map(chunk => trenHargaApi.batch(chunk)))
      .then(responses => {
        const merged = {};
        responses.forEach(res => {
          if (res.status === "fulfilled" && res.value?.data?.results) {
            Object.assign(merged, res.value.data.results);
          }
        });
        setTrenData(merged);
      })
      .finally(() => setLoadingTren(false));
  }, [catalog]);

  // Load benchmark usage
  useEffect(() => {
    if (benchmarkFetchedRef.current) return;
    benchmarkFetchedRef.current = true;
    
    // Ambil data 90 hari terakhir, filter bahan baku agar benchmark akurat
    const today = new Date();
    const d90 = new Date(today);
    d90.setDate(d90.getDate() - 90);
    const fmt = (d) => d.toISOString().slice(0, 10);

    analitikDapurApi.bahanBaku({ 
      start_date: fmt(d90), 
      end_date: fmt(today),
      jenis_po: "bahan_baku",
    })
      .then(res => {
        if (res.data && res.data.items) {
          const map = {};
          const pmByDapur = Object.fromEntries(
            (res.data.dapurs || []).map(dapur => [String(dapur.id), Number(dapur.total_pm) || 0])
          );
          const items = res.data.items;
          const chickenGroups = {};

          items.forEach(it => {
            const conversion = getUnitConversion(it.satuan);
            let qtyBase = 0;
            let totalPm = 0;
            Object.entries(it.per_dapur || {}).forEach(([dapurId, usage]) => {
              const qty = Number(usage.qty) || 0;
              const pm = pmByDapur[dapurId] || 0;
              if (qty > 0 && pm > 0) {
                qtyBase += qty * conversion.toBase;
                totalPm += pm;
              }
            });

            if (qtyBase > 0 && totalPm > 0) {
              map[it.nama_item.toLowerCase()] = {
                avg_per_100_pm: (qtyBase / totalPm * 100) / conversion.toBase,
                satuan: it.satuan,
              };
            }

            if (isRawChickenItem(it) && conversion.key) {
              chickenGroups[conversion.key] = chickenGroups[conversion.key] || [];
              chickenGroups[conversion.key].push({ item: it, conversion });
            }
          });

          Object.values(chickenGroups).forEach(group => {
            const qtyByDapur = {};
            group.forEach(({ item, conversion }) => {
              Object.entries(item.per_dapur || {}).forEach(([dapurId, usage]) => {
                const qty = Number(usage.qty) || 0;
                if (qty > 0) {
                  qtyByDapur[dapurId] = (qtyByDapur[dapurId] || 0) + qty * conversion.toBase;
                }
              });
            });

            const activeDapurs = Object.keys(qtyByDapur).filter(dapurId => pmByDapur[dapurId] > 0);
            const totalPm = activeDapurs.reduce((sum, dapurId) => sum + pmByDapur[dapurId], 0);
            if (totalPm <= 0) return;

            const itemUsages = group.map(({ item, conversion }) => ({
              item,
              conversion,
              qtyBase: activeDapurs.reduce((sum, dapurId) => {
                return sum + (Number(item.per_dapur?.[dapurId]?.qty) || 0) * conversion.toBase;
              }, 0),
            }));
            const totalQtyBase = itemUsages.reduce((sum, usage) => sum + usage.qtyBase, 0);
            if (totalQtyBase <= 0) return;

            const historicalPer100Pm = totalQtyBase / totalPm * 100;
            const minimumPer100Pm = group[0].conversion.key === "weight"
              ? itemUsages.reduce((sum, usage) => {
                const share = usage.qtyBase / totalQtyBase;
                return sum + share * chickenPortionKgPerPm(usage.item.nama_item) * 100;
              }, 0)
              : 0;
            const recommendedPer100Pm = Math.max(historicalPer100Pm, minimumPer100Pm);

            itemUsages.forEach(({ item, conversion, qtyBase }) => {
              if (qtyBase <= 0) return;
              map[item.nama_item.toLowerCase()] = {
                avg_per_100_pm: (recommendedPer100Pm * qtyBase / totalQtyBase) / conversion.toBase,
                satuan: item.satuan,
                source: "ayam-gabungan",
                portion_floor: minimumPer100Pm > historicalPer100Pm,
              };
            });
          });

          setBenchmarks(map);
        }
      })
      .catch(() => {});
  }, []);

  const fetchPagu = useCallback(async (dapur_id, tanggal) => {
    if (!dapur_id || !tanggal) {
      setPaguInfo(null);
      setBudgetBreakdown(null);
      setPaguContext(null);
      setLoadingPagu(false);
      return;
    }
    setLoadingPagu(true);
    setPaguInfo(null);
    setBudgetBreakdown(null);
    setPaguContext(null);
    try {
      const [paguResponse, breakdownResponse] = await Promise.all([
        jadwalPMApi.paguCheck(dapur_id, tanggal),
        poApi.budgetBreakdown(dapur_id, tanggal),
      ]);
      setPaguInfo(paguResponse.data);
      setBudgetBreakdown(breakdownResponse.data);
      setPaguContext({ dapur_id: String(dapur_id), tanggal });
    } catch (requestError) {
      setPaguInfo(null);
      setBudgetBreakdown(null);
      setPaguContext(null);
      setError(getApiErrorMessage(requestError, "Gagal memuat pagu dan breakdown Jadwal PM"));
    }
    finally { setLoadingPagu(false); }
  }, []);

  useEffect(() => {
    fetchPagu(form.dapur_id, form.tanggal_po);
  }, [form.dapur_id, form.tanggal_po, fetchPagu]);

  const handleQtyChange = (hargaItem, qtyStr) => {
    const id = hargaItem.item.id;
    if (qtyStr === "") {
      setCart(current => {
        const updated = { ...current };
        delete updated[id];
        return updated;
      });
      return;
    }
    const qty = Number(qtyStr);
    if (!Number.isFinite(qty) || qty < 0) return;
    setCart(current => ({
      ...current,
      [id]: {
        ...current[id],
        item_id: id, nama_item: hargaItem.item.nama_item,
        satuan: hargaItem.item.satuan, harga_satuan: hargaItem.harga_beli, harga_jual: hargaItem.harga_jual,
        qty,
        qtyInput: qtyStr,
        kategori: hargaItem.item.kategori,
        supplier_id: current[id]?.supplier_user_modified
          && current[id]?.supplier_context === String(form.dapur_id)
          ? current[id].supplier_id
          : supplierRecommendations[String(id)]?.supplier_id ?? null,
        supplier_name: current[id]?.supplier_user_modified
          && current[id]?.supplier_context === String(form.dapur_id)
          ? current[id].supplier_name
          : supplierRecommendations[String(id)]?.supplier_nama ?? "",
        supplier_source: current[id]?.supplier_user_modified
          && current[id]?.supplier_context === String(form.dapur_id)
          ? current[id].supplier_source
          : supplierRecommendations[String(id)]?.source ?? "",
        supplier_history_date: current[id]?.supplier_user_modified
          && current[id]?.supplier_context === String(form.dapur_id)
          ? current[id].supplier_history_date
          : supplierRecommendations[String(id)]?.tanggal_belanja ?? null,
        supplier_user_modified: current[id]?.supplier_user_modified ?? false,
        supplier_context: String(form.dapur_id),
        user_modified: true,
      },
    }));
  };

  const handleQtyBlur = (id) => {
    setCart(current => {
      const entry = current[id];
      if (!entry || Number(entry.qty) > 0) return current;
      const updated = { ...current };
      delete updated[id];
      return updated;
    });
  };

  const handleSupplierCreated = useCallback((created) => {
    if (!created?.id) return;
    setSupplierList(current => {
      if (current.some(item => String(item.id) === String(created.id))) return current;
      return [...current, created].sort((a, b) => (a.nama || "").localeCompare(b.nama || "", "id"));
    });
  }, []);

  const handleSupplierChange = (key, supplierId, supplierObj) => {
    const supplier = supplierObj || supplierList.find(item => String(item.id) === String(supplierId));
    setCart(current => ({
      ...current,
      [key]: {
        ...current[key],
        supplier_id: supplierId ? Number(supplierId) : null,
        supplier_name: supplier?.nama ?? "",
        supplier_source: supplierId ? "pilihan_manual" : "",
        supplier_history_date: null,
        supplier_user_modified: true,
        supplier_context: String(form.dapur_id),
      },
    }));
  };

  const applyBulkSupplier = (onlyUnassigned = true) => {
    if (!bulkSupplierId) return;
    const supplier = supplierList.find(item => String(item.id) === String(bulkSupplierId));
    if (!supplier) return;
    setCart(current => {
      const updated = {};
      Object.entries(current).forEach(([key, item]) => {
        if (onlyUnassigned && item.supplier_id != null) {
          updated[key] = item;
          return;
        }
        updated[key] = {
          ...item,
          supplier_id: supplier.id,
          supplier_name: supplier.nama,
          supplier_source: "pilihan_manual",
          supplier_history_date: null,
          supplier_user_modified: true,
          supplier_context: String(form.dapur_id),
        };
      });
      return updated;
    });
  };

  const handleAddManualItem = () => {
    if (!manualItem.nama_item || !manualItem.qty || !manualItem.harga_satuan) {
      alert("Lengkapi nama item, qty, dan harga beli");
      return;
    }
    const qtyVal = parseFloat(manualItem.qty);
    const hargaBeli = parseFloat(manualItem.harga_satuan);
    if (!Number.isFinite(qtyVal) || qtyVal <= 0 || !Number.isFinite(hargaBeli) || hargaBeli < 0) {
      alert("Qty dan harga beli harus berupa angka positif yang valid");
      return;
    }
    // Akuntan tidak mengisi harga jual — dihitung otomatis dari margin
    const parsedHargaJual = parseFloat(manualItem.harga_jual);
    const hargaJual = (isAdmin && manualItem.harga_jual && Number.isFinite(parsedHargaJual) && parsedHargaJual >= 0)
      ? parsedHargaJual
      : hargaBeli * (1 + margin / 100);
    const id = `manual-${Date.now()}`;
    setCart({
      ...cart,
      [id]: {
        item_id: null,
        nama_item: manualItem.nama_item.trim(),
        satuan: manualItem.satuan,
        qty: qtyVal,
        harga_satuan: hargaBeli,
        harga_jual: hargaJual,
        kategori: "lainnya",
        supplier_id: manualItem.supplier_id ?? null,
        supplier_name: manualItem.supplier_name ?? "",
        supplier_source: manualItem.supplier_id ? "pilihan_manual" : "",
        supplier_history_date: null,
        supplier_user_modified: Boolean(manualItem.supplier_id),
        supplier_context: String(form.dapur_id),
        user_modified: true,
      }
    });
    setManualItem({
      nama_item: "",
      satuan: "pcs",
      qty: "",
      harga_satuan: "",
      harga_jual: "",
      supplier_id: null,
      supplier_name: "",
    });
  };

  const removeFromCart = (key) => {
    const nc = { ...cart };
    delete nc[key];
    setAiSummary(null);
    setCart(nc);
  };

  const handleCartQtyInput = (key, value) => {
    if (value !== "" && (!Number.isFinite(Number(value)) || Number(value) < 0)) return;
    setCart(current => ({
      ...current,
      [key]: {
        ...current[key],
        qty: value === "" ? "" : Number(value),
        qtyInput: value,
        user_modified: true,
      },
    }));
  };

  const handleAiRecommendation = useCallback(async (automatic = false) => {
    const dapurId = Number(form.dapur_id);
    if (!Number.isInteger(dapurId) || dapurId <= 0 || !/^\d{4}-\d{2}-\d{2}$/.test(form.tanggal_po || "")) {
      setError("Pilih dapur dan tanggal PO yang valid terlebih dahulu");
      return;
    }
    if (form.jenis_po !== "bahan_baku") {
      setError("Rekomendasi AI saat ini tersedia untuk PO bahan baku");
      return;
    }
    const toNonNegativeNumber = (value) => {
      const n = Number(value);
      return Number.isFinite(n) && n > 0 ? n : 0;
    };
    const validCatalog = catalog.filter(hargaItem => hargaItem?.item?.id != null && hargaItem?.item?.nama_item);
    const catalogByItemId = Object.fromEntries(
      validCatalog.map(hargaItem => [String(hargaItem.item.id), hargaItem])
    );
    const catalogItems = validCatalog.map(hargaItem => ({
      key: String(hargaItem.item.id),
      item_id: hargaItem.item.id,
      nama_item: String(hargaItem.item.nama_item),
      satuan: hargaItem.item.satuan ?? null,
      qty: toNonNegativeNumber(cart[String(hargaItem.item.id)]?.qty),
      harga_jual: toNonNegativeNumber(hargaItem.harga_jual) || toNonNegativeNumber(hargaItem.harga_beli),
    }));
    const manualItems = Object.entries(cart)
      .filter(([, item]) => item.item_id == null && item?.nama_item)
      .map(([key, item]) => ({
        key: String(key),
        item_id: null,
        nama_item: String(item.nama_item),
        satuan: item.satuan ?? null,
        qty: toNonNegativeNumber(item.qty),
        harga_jual: toNonNegativeNumber(item.harga_jual) || toNonNegativeNumber(item.harga_satuan),
      }));
    const items = [...catalogItems, ...manualItems];
    if (items.length === 0) {
      setError("Katalog harga belum tersedia untuk rekomendasi");
      return;
    }

    const requestId = ++recommendationRequestRef.current;
    const requestContext = `${form.dapur_id}|${form.tanggal_po}|${form.jenis_po}`;
    setAiLoading(true);
    setError("");
    try {
      const res = await poApi.recommend({
        dapur_id: dapurId,
        tanggal_po: form.tanggal_po,
        items,
      });
      if (
        requestId !== recommendationRequestRef.current ||
        requestContext !== recommendationContextRef.current
      ) return;

      setCart(current => {
        const updated = Object.fromEntries(
          Object.entries(current).filter(([, item]) => item.item_id == null)
        );
        res.data.recommendations.forEach(item => {
          const existing = current[item.key] || {};
          const supplierRecommendation = supplierRecommendations[String(item.item_id)];
          const preserveSupplier = existing.supplier_user_modified
            && existing.supplier_context === String(form.dapur_id);
          const currentSupplier = existing.supplier_context === String(form.dapur_id);
          const supplierFields = preserveSupplier
            ? {
              supplier_id: existing.supplier_id,
              supplier_name: existing.supplier_name,
              supplier_source: existing.supplier_source,
              supplier_history_date: existing.supplier_history_date,
              supplier_user_modified: true,
              supplier_context: String(form.dapur_id),
            }
            : {
              supplier_id: supplierRecommendation?.supplier_id
                ?? (currentSupplier ? existing.supplier_id : null),
              supplier_name: supplierRecommendation?.supplier_nama
                ?? (currentSupplier ? existing.supplier_name : ""),
              supplier_source: supplierRecommendation?.source
                ?? (currentSupplier ? existing.supplier_source : ""),
              supplier_history_date: supplierRecommendation?.tanggal_belanja
                ?? (currentSupplier ? existing.supplier_history_date : null),
              supplier_user_modified: false,
              supplier_context: String(form.dapur_id),
            };
          if (automatic && existing.user_modified) {
            updated[item.key] = {
              ...existing,
              ...supplierFields,
              recommended_qty: item.recommended_qty,
              recommendation_source: item.source,
              recommendation_observations: item.observations,
            };
            return;
          }
          if (item.recommended_qty <= 0) return;

          const catalogItem = catalogByItemId[String(item.item_id)];
          updated[item.key] = {
            ...existing,
            item_id: item.item_id,
            nama_item: item.nama_item,
            satuan: item.satuan,
            qty: item.recommended_qty,
            qtyInput: undefined,
            harga_satuan: existing.harga_satuan ?? catalogItem?.harga_beli ?? 0,
            harga_jual: existing.harga_jual ?? catalogItem?.harga_jual ?? item.harga_jual,
            kategori: existing.kategori ?? catalogItem?.item?.kategori ?? "lainnya",
            ...supplierFields,
            recommended_qty: item.recommended_qty,
            recommendation_source: item.source,
            recommendation_observations: item.observations,
            user_modified: false,
          };
        });
        return updated;
      });
      setAiSummary(res.data);
    } catch (err) {
      if (requestId === recommendationRequestRef.current) {
        setError(getApiErrorMessage(err, "Gagal menghitung rekomendasi dari histori belanja"));
      }
    } finally {
      if (requestId === recommendationRequestRef.current) setAiLoading(false);
    }
  }, [catalog, cart, form.dapur_id, form.jenis_po, form.tanggal_po, supplierRecommendations]);

  useEffect(() => {
    if (
      !form.dapur_id ||
      !form.tanggal_po ||
      form.jenis_po !== "bahan_baku" ||
      loadingPagu ||
      !catalog.length ||
      !paguInfo?.jadwal_ada ||
      paguContext?.dapur_id !== String(form.dapur_id) ||
      paguContext?.tanggal !== form.tanggal_po
    ) {
      autoRecommendationKeyRef.current = "";
      return;
    }

    const key = `${form.dapur_id}|${form.tanggal_po}`;
    if (autoRecommendationKeyRef.current === key) return;
    autoRecommendationKeyRef.current = key;
    handleAiRecommendation(true);
  }, [
    catalog.length,
    form.dapur_id,
    form.jenis_po,
    form.tanggal_po,
    handleAiRecommendation,
    loadingPagu,
    paguContext,
    paguInfo?.jadwal_ada,
  ]);

  const handleSave = async () => {
    if (!form.dapur_id) { setError("Pilih dapur terlebih dahulu"); return; }
    if (!form.tanggal_po) { setError("Tanggal PO wajib diisi"); return; }
    const cartItems = Object.values(cart).filter(item => Number(item.qty) > 0);
    if (cartItems.length === 0) { setError("Keranjang belanja kosong!"); return; }

    setSaving(true); setError("");
    try {
      // Cek apakah sudah ada PO draft untuk dapur + tanggal yang sama & jenis_po yang sama
      const existingDraft = await poApi.findDraft(parseInt(form.dapur_id), form.tanggal_po, form.jenis_po);
      if (existingDraft) {
        // Sudah ada PO draft — tambahkan item-item ke PO yang ada
        for (const item of cartItems) {
          await poApi.addDetail(existingDraft.id, {
            item_id: item.item_id,
            supplier_id: item.supplier_id ?? undefined,
            qty: item.qty,
            harga_satuan: item.harga_satuan,
            harga_jual: item.harga_jual,
            satuan: item.satuan,
            nama_item_raw: item.nama_item,
          });
        }
        router.push(`/po/${existingDraft.id}`);
        return;
      }

      if (form.jenis_po !== "ops") {
        const verifyRes = await poApi.verifyJadwal(form.dapur_id, form.tanggal_po);
        if (!verifyRes.data.exists) {
          const availDates = verifyRes.data.available_dates || "Tidak ada jadwal tersedia";
          setError(
            `Jadwal PM belum diisi untuk tanggal ${form.tanggal_po}. ` +
            `Jadwal tersedia: ${availDates}. ` +
            `Hubungi admin untuk mengisi jumlah penerima manfaat.`
          );
          setSaving(false);
          return;
        }
      }

      const poPayload = {
        nomor_po: form.nomor_po.trim() || `PO-${Date.now()}`,
        dapur_id: parseInt(form.dapur_id),
        tanggal_po: form.tanggal_po,
        tanggal_kirim: form.tanggal_kirim || null,
        catatan: form.catatan,
        jenis_po: form.jenis_po,
        details: cartItems.map(item => ({
          item_id: item.item_id,
          supplier_id: item.supplier_id ?? undefined,
          qty: item.qty,
          harga_satuan: item.harga_satuan,
          harga_jual: item.harga_jual,
          satuan: item.satuan,
          nama_item_raw: item.nama_item,
        })),
      };
      const poRes = await poApi.create(poPayload);
      router.push(`/po/${poRes.data.id}`);
    } catch (err) {
      setError(getApiErrorMessage(err, "Gagal menyimpan PO"));
      setSaving(false);
    }
  };


  const isAkuntan = user?.role === "akuntan";
  const getDisplayPrice = (h) => isAkuntan ? (Number(h.harga_jual) || Number(h.harga_beli) || 0) : (Number(h.harga_beli) || 0);
  const getCartDisplayPrice = (i) => isAkuntan ? (Number(i.harga_jual) || Number(i.harga_satuan) || 0) : (Number(i.harga_satuan) || 0);

  const cartTotal = Object.values(cart).reduce((s, i) => s + i.qty * i.harga_satuan, 0);
  const cartTotalJual = Object.values(cart).reduce((s, i) => s + i.qty * (Number(i.harga_jual) || Number(i.harga_satuan) || 0), 0);
  const displayTotal = isAkuntan ? cartTotalJual : cartTotal;

  const filteredCatalog = catalog.filter(h => {
    const matchSearch = h.item.nama_item.toLowerCase().includes(search.toLowerCase());
    const matchKat = !kategoriFilter || h.item.kategori === kategoriFilter;
    return matchSearch && matchKat;
  });

  const sisaMingguan = paguInfo ? Number(paguInfo.sisa_limit_mingguan) : Infinity;
  const budgetExceeded = form.jenis_po !== "ops" && paguInfo?.limit_mingguan > 0 && cartTotalJual > sisaMingguan;

  // Cek item di cart yang tren naik tajam
  const cartWarnings = Object.values(cart).filter(item => {
    const t = trenData[item.nama_item.toLowerCase()];
    return t && t.trend === "naik" && Math.abs(t.trend_pct) >= 8;
  });

  // Hitung jumlah PM untuk hari ini
  const totalPMToday = (paguInfo?.jumlah_pm_kecil || 0) + (paguInfo?.jumlah_pm_besar || 0) || paguInfo?.jumlah_pm || 0;
  const modelRecommendations = aiSummary?.recommendations || [];
  const recommendationsByItem = new Map(
    modelRecommendations
      .filter(item => item.item_id != null)
      .map(item => [String(item.item_id), item])
  );
  const recommendedItemCount = modelRecommendations.filter(item => Number(item.recommended_qty) > 0).length;

  // Evaluasi setiap item di keranjang terhadap benchmark
  const qtyAlerts = Object.entries(cart).reduce((acc, [k, item]) => {
    const bMark = benchmarks[item.nama_item.toLowerCase()];
    if (bMark && totalPMToday > 0) {
      const expectedQty = (bMark.avg_per_100_pm * totalPMToday) / 100;
      if (expectedQty > 0) {
        const ratio = item.qty / expectedQty;
        if (ratio > 2.0) {
          acc.critical.push({ nama: item.nama_item, expectedQty: expectedQty.toFixed(1), actualQty: item.qty, satuan: bMark.satuan, ratio: ratio.toFixed(1) });
        } else if (ratio > 1.5) {
          acc.warning.push({ nama: item.nama_item, expectedQty: expectedQty.toFixed(1), actualQty: item.qty, satuan: bMark.satuan, ratio: ratio.toFixed(1) });
        }
      }
    }
    return acc;
  }, { critical: [], warning: [] });

  const hasHardBlock = form.jenis_po !== "ops" && qtyAlerts.critical.length > 0;

  return (
    <div>
      <style>{`
        @keyframes slideRight { from { transform: translateX(60px); opacity:0; } to { transform:none; opacity:1; } }
        .tren-btn { background: none; border: none; cursor: pointer; padding: 2px 5px; border-radius: 4px; font-size: 13; }
        .tren-btn:hover { background: #f1f5f9; }
        .catalog-row:hover { background: rgba(99,102,241,0.03); }
        .po-create-layout { display: flex; gap: 24px; align-items: flex-start; }
        .po-create-catalog { flex: 1.85; min-width: 0; }
        .po-create-summary { flex: 1.15; min-width: 340px; }
        .po-recommendation-panel { border: 1px solid #c7d2fe; border-radius: 14px; padding: 14px; margin-bottom: 16px; background: linear-gradient(145deg, #f8faff, #eef2ff); }
        .po-recommendation-stat { flex: 1; min-width: 85px; background: rgba(255,255,255,0.78); border: 1px solid rgba(148,163,184,0.2); border-radius: 10px; padding: 9px 10px; }
        .po-qty-input { width: 92px; text-align: right; font-weight: 700; }
        .po-cart-item { border: 1px solid var(--color-border); border-radius: 10px; padding: 10px 12px; margin-bottom: 10px; background: #ffffff; }
        .po-supplier-bulk { border: 1px solid #e2e8f0; background: #f8fafc; border-radius: 10px; padding: 10px 12px; margin-bottom: 12px; }
        @media (max-width: 1050px) {
          .po-create-layout { flex-direction: column; }
          .po-create-catalog, .po-create-summary { width: 100%; min-width: 0; flex: auto; }
        }
      `}</style>

      <div className="page-header">
        <div>
          <h1 className="page-title">Buat PO Manual</h1>
          <p className="page-subtitle">Qty rekomendasi dari transaksi belanja aktual. Periksa dan edit sebelum menyimpan.</p>
        </div>
        <div style={{ display: "flex", gap: 8 }}>
          <Link href="/harga-analitik" className="btn btn-ghost" style={{ fontSize: 13 }}>
            📊 Tren Harga
          </Link>
          <Link href="/po" className="btn btn-ghost">← Kembali</Link>
        </div>
      </div>

      {error && <div className="alert alert-error">{error}</div>}

      {/* Warning item naik tajam */}
      {cartWarnings.length > 0 && (
        <div style={{ background: "#fffbeb", border: "1px solid #fde68a", borderRadius: 10, padding: "10px 14px", marginBottom: 12, fontSize: 13, color: "#92400e" }}>
          ⚠️ <strong>Perhatian Tren Harga:</strong>{" "}
          {cartWarnings.map(w => {
            const t = trenData[w.nama_item.toLowerCase()];
            return `${w.nama_item} (↑${Math.abs(t?.trend_pct || 0)}%)`;
          }).join(", ")} mengalami kenaikan harga signifikan.
        </div>
      )}

      {/* Form PO Header */}
      <div className="form-grid" style={{ marginBottom: 16 }}>
        {(!user || !["operator", "akuntan"].includes(user.role)) && (
          <div className="form-group">
            <label className="form-label">Dapur *</label>
            <select className="form-control" value={form.dapur_id}
              onChange={e => setForm({ ...form, dapur_id: e.target.value })}>
              <option value="">-- Pilih Dapur --</option>
              {dapurList.map(d => <option key={d.id} value={d.id}>{d.nama}</option>)}
            </select>
          </div>
        )}
        <div className="form-group">
          <label className="form-label">Nomor PO (Opsional)</label>
          <input className="form-control" placeholder="Kosongkan untuk otomatis"
            value={form.nomor_po} onChange={e => setForm({ ...form, nomor_po: e.target.value })} />
        </div>
        <div className="form-group">
          <label className="form-label">Tanggal PO *</label>
          <input type="date" className="form-control" value={form.tanggal_po}
            onChange={e => setForm({ ...form, tanggal_po: e.target.value })} />
        </div>
        <div className="form-group">
          <label className="form-label">Tanggal Kirim</label>
          <input type="date" className="form-control" value={form.tanggal_kirim}
            onChange={e => setForm({ ...form, tanggal_kirim: e.target.value })} />
        </div>
        <div className="form-group">
          <label className="form-label">Kategori PO *</label>
          <select className="form-control" value={form.jenis_po}
            onChange={e => setForm({ ...form, jenis_po: e.target.value })}>
            <option value="bahan_baku">📦 Bahan Baku (Terikat Pagu)</option>
            <option value="ops">⚙️ Operasional / OPS (Bebas Pagu)</option>
          </select>
        </div>
      </div>

      {/* Pagu Widget */}
      {form.jenis_po !== "ops" && (
        loadingPagu ? (
          <div style={{ marginBottom: 16, color: "var(--color-muted)", fontSize: 13 }}>⏳ Memuat info pagu...</div>
        ) : (
          <PaguWidget pagu={paguInfo} budgetBreakdown={budgetBreakdown} plannedSpend={cartTotalJual} />
        )
      )}

      <div className="po-create-layout">
        {/* Catalog */}
        <div className="card po-create-catalog">
          <div className="card-header">
            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <div className="card-title">Katalog Harga Aktif</div>
              {loadingTren && (
                <span style={{ fontSize: 11, color: "var(--color-muted)", background: "#f1f5f9", padding: "2px 8px", borderRadius: 99 }}>
                  📊 Memuat tren...
                </span>
              )}
            </div>
            <input className="form-control" placeholder="Cari item..." style={{ width: 200 }}
              value={search} onChange={e => setSearch(e.target.value)} />
          </div>

          {/* Category Tabs */}
          <div style={{ display: "flex", gap: 0, marginBottom: 12, borderBottom: "1px solid var(--color-border)" }}>
            {KATEGORI_TAB.map(t => (
              <button key={t.value}
                onClick={() => setKategoriFilter(t.value)}
                style={{
                  padding: "8px 16px", border: "none", background: "none", cursor: "pointer",
                  fontWeight: kategoriFilter === t.value ? 700 : 400,
                  color: kategoriFilter === t.value ? "var(--color-primary)" : "var(--color-muted)",
                  borderBottom: kategoriFilter === t.value ? "2px solid var(--color-primary)" : "2px solid transparent",
                  fontSize: 13,
                }}>
                {t.label}
              </button>
            ))}
          </div>

          <div className="table-wrapper" style={{ maxHeight: 520, overflowY: "auto" }}>
            {loading ? (
              <div style={{ padding: 24, textAlign: "center", color: "var(--color-muted)" }}>Memuat katalog...</div>
            ) : (
              <table>
                <thead>
                  <tr>
                    <th>Item</th>
                    <th>Satuan</th>
                    <th style={{ textAlign: "right" }}>Harga</th>
                    <th>📈 Tren</th>
                    {totalPMToday > 0 && <th style={{ textAlign: "right", color: "#6366f1", fontSize: 11 }}>📊 Rec. Qty<br/><span style={{fontWeight: 400}}>({totalPMToday} PM)</span></th>}
                    <th style={{ width: 120 }}>Pesan (Qty)</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredCatalog.map(h => {
                    const id = h.item.id;
                    const val = cart[id]?.qtyInput ?? cart[id]?.qty ?? "";
                    const namaKey = h.item.nama_item.toLowerCase();
                    const tren = trenData[namaKey];
                    const bMark = benchmarks[namaKey];
                    const modelRec = recommendationsByItem.get(String(id));
                    const recQty = (bMark && totalPMToday > 0) ? ((bMark.avg_per_100_pm * totalPMToday) / 100) : null;
                    const qtyVal = Number(cart[id]?.qty) || 0;
                    const isOverCritical = recQty && qtyVal > recQty * 2;
                    const isOverWarning = recQty && qtyVal > recQty * 1.5 && !isOverCritical;
                    let rowBg = cart[id] ? "rgba(99,102,241,0.04)" : "";
                    if (isOverCritical) rowBg = "rgba(239,68,68,0.06)";
                    else if (isOverWarning) rowBg = "rgba(245,158,11,0.06)";
                    return (
                      <tr key={h.id} className="catalog-row" style={{ background: rowBg }}>
                        <td style={{ fontWeight: 600 }}>
                          {h.item.nama_item}
                          {isOverCritical && <span style={{ display: "block", fontSize: 10, color: "#dc2626", fontWeight: 700 }}>🚫 Jauh melebihi batas wajar</span>}
                          {isOverWarning && <span style={{ display: "block", fontSize: 10, color: "#b45309", fontWeight: 600 }}>⚠️ Melebihi rata-rata</span>}
                        </td>
                        <td>{h.item.satuan}</td>
                        <td style={{ textAlign: "right" }} className="rupiah">{formatRupiah(getDisplayPrice(h))}</td>
                        <td>
                          {tren && tren.trend ? (
                            <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                              <TrendBadge tren={tren.trend} pct={tren.trend_pct} />
                              <button
                                className="tren-btn"
                                title="Lihat detail tren harga"
                                onClick={() => setSelectedTren(h.item.nama_item)}
                              >
                                <Sparkline data={tren.sparkline}
                                  color={TREND_CONFIG[tren.trend]?.color || "#6366f1"} />
                              </button>
                            </div>
                          ) : (
                            <span style={{ fontSize: 11, color: "var(--color-muted)" }}>
                              {loadingTren ? "..." : "—"}
                            </span>
                          )}
                        </td>
                        {totalPMToday > 0 && (
                          <td style={{ textAlign: "right", fontSize: 11, color: modelRec?.recommended_qty > 0 || recQty ? "#6366f1" : "var(--color-muted)" }}>
                            {modelRec?.recommended_qty > 0 ? `~${Number(modelRec.recommended_qty).toFixed(2)} ${h.item.satuan}` : recQty ? `~${recQty.toFixed(1)} ${h.item.satuan}` : "—"}
                            {modelRec?.recommended_qty > 0 ? (
                              <div style={{ fontSize: 9, color: "var(--color-muted)" }}>
                                {modelRec.source === "random_forest" ? "Model histori" : `${modelRec.observations} hari histori`}
                              </div>
                            ) : bMark?.source === "ayam-gabungan" && (
                              <div style={{ fontSize: 9, color: "var(--color-muted)" }}>
                                {bMark.portion_floor ? "min. porsi ayam" : "gabungan ayam"}
                              </div>
                            )}
                          </td>
                        )}
                        <td>
                          <input
                            type="number" min="0" step="0.01"
                            className="form-control"
                            placeholder="0" value={val}
                            style={{
                              minWidth: 88,
                              textAlign: "right",
                              ...(isOverCritical ? { borderColor: "#ef4444", background: "#fef2f2" } : isOverWarning ? { borderColor: "#f59e0b" } : {}),
                            }}
                            onChange={e => handleQtyChange(h, e.target.value)}
                            onBlur={() => handleQtyBlur(id)}
                          />
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            )}
          </div>
        </div>

        {/* Cart Summary */}
        <div style={{ flex: 1 }}>

          {/* Manual Item Form */}
          <div className="card" style={{ marginBottom: 20 }}>
            <div className="card-title" style={{ marginBottom: 12 }}>Tambah Item Manual</div>
            <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
              <input className="form-control" placeholder="Nama Item Baru"
                value={manualItem.nama_item} onChange={e => setManualItem({ ...manualItem, nama_item: e.target.value })} />
              <div style={{ display: "flex", gap: 10 }}>
                <input type="number" min="0" step="0.01" className="form-control" placeholder="Qty" style={{ flex: 1 }}
                    value={manualItem.qty} onChange={e => setManualItem({ ...manualItem, qty: e.target.value })} />
                <input className="form-control" placeholder="Satuan (pcs, kg, dll)" style={{ flex: 1 }}
                  value={manualItem.satuan} onChange={e => setManualItem({ ...manualItem, satuan: e.target.value })} />
              </div>
              <div style={{ display: "grid", gridTemplateColumns: isAdmin ? "1fr 1fr" : "1fr", gap: 10 }}>
                <input type="number" min="0" step="1" className="form-control" placeholder="Harga Beli"
                  value={manualItem.harga_satuan} onChange={e => setManualItem({ ...manualItem, harga_satuan: e.target.value })} />
                {isAdmin && (
                  <input type="number" min="0" step="1" className="form-control" placeholder="Harga Jual"
                    value={manualItem.harga_jual} onChange={e => setManualItem({ ...manualItem, harga_jual: e.target.value })} />
                )}
              </div>
              {!isAdmin && manualItem.harga_satuan && (
                <div style={{ fontSize: 11, color: "var(--color-muted)", padding: "5px 8px", background: "#f8fafc", borderRadius: 6 }}>
                  💡 Harga Jual dihitung otomatis dari margin katalog aktif.
                </div>
              )}
              {canSelectSupplier && (
                <div>
                  <label className="form-label" style={{ fontSize: 11, marginBottom: 4 }}>Supplier (Opsional)</label>
                  <SupplierPicker
                    compact
                    suppliers={supplierList}
                    value={manualItem.supplier_id}
                    fallbackName={manualItem.supplier_name}
                    placeholder="Pilih atau tambah supplier baru..."
                    allowCreate={canCreateSupplier}
                    onChange={(supplierId, supplierObj) =>
                      setManualItem(prev => ({
                        ...prev,
                        supplier_id: supplierId,
                        supplier_name: supplierObj?.nama || "",
                      }))
                    }
                    onSupplierCreated={handleSupplierCreated}
                  />
                </div>
              )}
              <button className="btn btn-primary" onClick={handleAddManualItem}>+ Tambah ke PO</button>
            </div>
            <div style={{ fontSize: 11, color: "var(--color-muted)", marginTop: 8 }}>
              *Item manual akan otomatis tersimpan ke Master Item.
            </div>
          </div>

          <div className="card po-create-summary">
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, marginBottom: 12 }}>
              <div className="card-title">Ringkasan PO</div>
              {Object.values(cart).length > 0 && (() => {
                const itemsInCart = Object.values(cart);
                const withSupplier = itemsInCart.filter(i => i.supplier_id != null).length;
                const allMapped = withSupplier === itemsInCart.length;
                return (
                  <span style={{
                    fontSize: 11,
                    fontWeight: 700,
                    padding: "3px 9px",
                    borderRadius: 99,
                    background: allMapped ? "#ecfdf5" : "#fffbeb",
                    color: allMapped ? "#047857" : "#b45309",
                    border: `1px solid ${allMapped ? "#a7f3d0" : "#fde68a"}`,
                  }}>
                    {withSupplier}/{itemsInCart.length} bersupplier
                  </span>
                );
              })()}
            </div>
            <div className="po-recommendation-panel">
              <div style={{ display: "flex", gap: 10, alignItems: "flex-start", marginBottom: 10 }}>
                <span style={{ width: 34, height: 34, borderRadius: 10, display: "grid", placeItems: "center", background: "#e0e7ff", fontSize: 18 }}>✨</span>
                <div style={{ flex: 1 }}>
                  <div style={{ fontSize: 13, fontWeight: 800, color: "#312e81" }}>Isi otomatis dari histori</div>
                  <div style={{ fontSize: 11, color: "#64748b", lineHeight: 1.45, marginTop: 3 }}>
                    Model memakai transaksi aktual yang terhubung ke PO dapur ini selama 12 bulan terakhir. Qty tetap bisa diedit.
                  </div>
                </div>
              </div>
              <button
                className="btn btn-primary"
                style={{ width: "100%", justifyContent: "center" }}
                disabled={aiLoading || !form.dapur_id || !form.tanggal_po || catalog.length === 0 || form.jenis_po !== "bahan_baku" || !paguInfo?.jadwal_ada}
                onClick={() => handleAiRecommendation(false)}
              >
                {aiLoading ? "Menganalisis transaksi..." : aiSummary ? "↻ Perbarui rekomendasi" : "✨ Rekomendasikan & isi otomatis"}
              </button>
              {aiLoading && (
                <div style={{ fontSize: 11, color: "#64748b", textAlign: "center", marginTop: 8 }}>
                  Mencocokkan histori item, jumlah PM, dan sisa pagu...
                </div>
              )}
              {aiSummary && (
                <div style={{ marginTop: 12 }}>
                  <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                    <div className="po-recommendation-stat">
                      <div style={{ fontSize: 10, color: "#64748b" }}>ITEM TERISI</div>
                      <div style={{ fontSize: 16, fontWeight: 800, color: "#4338ca" }}>{recommendedItemCount}</div>
                    </div>
                    <div className="po-recommendation-stat">
                      <div style={{ fontSize: 10, color: "#64748b" }}>TITIK HISTORI</div>
                      <div style={{ fontSize: 16, fontWeight: 800, color: "#334155" }}>{aiSummary.history_points}</div>
                    </div>
                    <div className="po-recommendation-stat">
                      <div style={{ fontSize: 10, color: "#64748b" }}>ESTIMASI</div>
                      <div style={{ fontSize: 13, fontWeight: 800, color: aiSummary.budget_limited ? "#b45309" : "#047857" }}>{formatRupiah(aiSummary.recommended_total)}</div>
                    </div>
                  </div>
                  <div style={{ marginTop: 9, fontSize: 11, lineHeight: 1.45, color: aiSummary.history_points ? "#475569" : "#92400e" }}>
                    {aiSummary.history_points
                      ? aiSummary.budget_limited
                        ? "Qty sudah disesuaikan dengan sisa pagu mingguan. Ubah input qty bila kebutuhan aktual berbeda."
                        : "Qty terisi dari histori transaksi aktual dan disesuaikan dengan PM. Ubah langsung bila tidak sesuai."
                      : "Belum ada histori transaksi aktual yang teralokasi ke PO untuk item ini. Tambahkan item manual dari katalog."}
                  </div>
                </div>
              )}
            </div>

            {Object.values(cart).length === 0 ? (
              <div style={{ color: "var(--color-muted)", fontSize: 13 }}>Belum ada item dipilih. Masukkan qty di tabel katalog untuk mulai menyusun PO.</div>
            ) : (
              <>
                {canSelectSupplier && (
                  <div className="po-supplier-bulk">
                    <div style={{ fontSize: 11, fontWeight: 700, color: "#334155", marginBottom: 6 }}>
                      Atur supplier cepat (atau tambah supplier baru)
                    </div>
                    <SupplierPicker
                      compact
                      suppliers={supplierList}
                      value={bulkSupplierId}
                      placeholder="Cari / buat supplier baru..."
                      allowCreate={canCreateSupplier}
                      onChange={(supplierId) => setBulkSupplierId(supplierId)}
                      onSupplierCreated={handleSupplierCreated}
                    />
                    <div style={{ display: "flex", gap: 6, marginTop: 6 }}>
                      <button
                        type="button"
                        className="btn btn-ghost btn-sm"
                        style={{ flex: 1, fontSize: 11, justifyContent: "center" }}
                        disabled={!bulkSupplierId}
                        onClick={() => applyBulkSupplier(true)}
                      >
                        Isi yg belum ada supplier
                      </button>
                      <button
                        type="button"
                        className="btn btn-ghost btn-sm"
                        style={{ flex: 1, fontSize: 11, justifyContent: "center" }}
                        disabled={!bulkSupplierId}
                        onClick={() => applyBulkSupplier(false)}
                      >
                        Terapkan ke semua
                      </button>
                    </div>
                  </div>
                )}

                <div style={{ marginBottom: 8 }}>
                {Object.entries(cart).map(([k, item]) => {
                  const tren = trenData[item.nama_item.toLowerCase()];
                  const bMark = benchmarks[item.nama_item.toLowerCase()];
                  let warningQty = null;
                  let isCritical = false;

                  if (bMark && totalPMToday > 0) {
                    const expectedQty = (bMark.avg_per_100_pm * totalPMToday) / 100;
                    if (expectedQty > 0) {
                      const ratio = item.qty / expectedQty;
                      if (ratio > 2.0) {
                        isCritical = true;
                        warningQty = `🚫 ${item.qty} ${bMark.satuan} = ${ratio.toFixed(1)}× rata-rata. Wajar: ~${expectedQty.toFixed(1)} ${bMark.satuan}`;
                      } else if (ratio > 1.5) {
                        warningQty = `⚠️ ${item.qty} ${bMark.satuan} = ${ratio.toFixed(1)}× rata-rata. Wajar: ~${expectedQty.toFixed(1)} ${bMark.satuan}`;
                      }
                    }
                  }

                  return (
                    <div key={k} className="po-cart-item" style={{
                      background: isCritical ? "rgba(239,68,68,0.04)" : undefined,
                      borderColor: isCritical ? "#fca5a5" : undefined,
                    }}>
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 8 }}>
                        <div style={{ flex: 1, minWidth: 0 }}>
                          <div style={{ fontWeight: 700, fontSize: 12.5, color: isCritical ? "#dc2626" : "#0f172a" }}>{item.nama_item}</div>
                          {warningQty && (
                            <div style={{ color: isCritical ? "#dc2626" : "#b45309", fontSize: 10, marginTop: 2, fontWeight: 700 }}>
                              {warningQty}
                            </div>
                          )}
                        </div>
                        <div style={{ textAlign: "right", flexShrink: 0 }}>
                          <div style={{ fontWeight: 700, fontSize: 12.5 }}>{formatRupiah((Number(item.qty) || 0) * getCartDisplayPrice(item))}</div>
                          <button onClick={() => removeFromCart(k)} style={{ color: "#dc2626", background: "none", border: "none", cursor: "pointer", fontSize: 11, padding: 0, marginTop: 2 }}>Hapus</button>
                        </div>
                      </div>

                      <div style={{ color: "var(--color-muted)", display: "flex", alignItems: "center", gap: 8, marginTop: 6, fontSize: 12 }}>
                        <input
                          type="number"
                          min="0"
                          step="0.001"
                          className="form-control po-qty-input"
                          aria-label={`Qty ${item.nama_item}`}
                          value={item.qtyInput ?? item.qty ?? ""}
                          onChange={e => handleCartQtyInput(k, e.target.value)}
                        />
                        <span>{item.satuan} × {formatRupiah(getCartDisplayPrice(item))}</span>
                      </div>

                      <div style={{ marginTop: 8 }}>
                        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 3 }}>
                          <label style={{ fontSize: 10.5, fontWeight: 700, color: "#475569" }}>
                            Supplier
                          </label>
                          <span style={{
                            fontSize: 10,
                            fontWeight: 600,
                            color: item.supplier_id ? "#047857" : "#b45309",
                          }}>
                            {loadingSupplierRecommendations
                              ? "Mencari histori..."
                              : item.supplier_source === "histori_transaksi_terakhir"
                                ? `Histori ${new Date(`${item.supplier_history_date}T00:00:00`).toLocaleDateString("id-ID")}`
                                : item.supplier_source === "pemetaan_dapur"
                                  ? "Pemetaan dapur"
                                  : item.supplier_source === "pilihan_manual"
                                    ? "Dipilih manual"
                                    : "Belum dipilih"}
                          </span>
                        </div>
                        <SupplierPicker
                          compact
                          suppliers={supplierList}
                          value={item.supplier_id}
                          fallbackName={item.supplier_name}
                          disabled={!canSelectSupplier}
                          allowCreate={canCreateSupplier}
                          placeholder="Pilih atau tambah supplier baru..."
                          onChange={(supplierId, supplierObj) => handleSupplierChange(k, supplierId, supplierObj)}
                          onSupplierCreated={handleSupplierCreated}
                        />
                      </div>

                      {item.recommendation_source && Number(item.qty) !== Number(item.recommended_qty) && (
                        <div style={{ marginTop: 5, fontSize: 10, color: "#4f46e5" }}>
                          Model menyarankan {Number(item.recommended_qty).toFixed(2)} {item.satuan}
                        </div>
                      )}
                      {tren && tren.trend && (
                        <div style={{ marginTop: 5 }}>
                          <TrendBadge tren={tren.trend} pct={tren.trend_pct} />
                        </div>
                      )}
                    </div>
                  );
                })}
                </div>
              </>
            )}

            <div style={{ padding: "12px 0", borderTop: "2px solid var(--color-border)" }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 8 }}>
                <span style={{ fontWeight: 700 }}>Total PO</span>
                <span className="rupiah" style={{
                  fontSize: 18, fontWeight: 800,
                  color: budgetExceeded ? "#ef4444" : "var(--color-primary)"
                }}>
                  {formatRupiah(displayTotal)}
                </span>
              </div>
              {paguInfo?.jadwal_ada && (
                <div style={{ fontSize: 12, color: "var(--color-muted)" }}>
                  Sisa limit minggu ini:{" "}
                  <strong style={{ color: budgetExceeded ? "#ef4444" : "inherit" }}>
                    {formatRupiah(sisaMingguan === Infinity ? 0 : sisaMingguan)}
                  </strong>
                </div>
              )}
            </div>

            {budgetExceeded && (
              <div style={{ background: "#fef2f2", border: "1px solid #fca5a5", borderRadius: 8, padding: "10px 14px", fontSize: 12, color: "#dc2626", marginBottom: 12 }}>
                ⚠️ Total melebihi sisa limit mingguan. PO bahan baku tidak dapat disimpan.
              </div>
            )}

            {/* Warning: item dengan qty kritis */}
            {hasHardBlock && (
              <div style={{ background: "#fef2f2", border: "1px solid #fca5a5", borderRadius: 8, padding: "10px 14px", fontSize: 12, color: "#dc2626", marginBottom: 12 }}>
                <div style={{ fontWeight: 700, marginBottom: 4 }}>🚫 PO tidak dapat disimpan — Qty melebihi 2× batas wajar:</div>
                {qtyAlerts.critical.map((a, i) => (
                  <div key={i}>• {a.nama}: {a.actualQty} {a.satuan} (wajar: ~{a.expectedQty} {a.satuan} untuk {totalPMToday} PM)</div>
                ))}
                <div style={{ marginTop: 6, color: "#9b1c1c", fontSize: 11 }}>Kurangi qty atau koordinasikan dengan admin sebelum menyimpan.</div>
              </div>
            )}

            {/* Soft warning: item dengan qty >1.5× */}
            {!hasHardBlock && qtyAlerts.warning.length > 0 && (
              <div style={{ background: "#fffbeb", border: "1px solid #fcd34d", borderRadius: 8, padding: "10px 14px", fontSize: 12, color: "#92400e", marginBottom: 12 }}>
                <div style={{ fontWeight: 700, marginBottom: 4 }}>⚠️ Qty melebihi rata-rata historis:</div>
                {qtyAlerts.warning.map((a, i) => (
                  <div key={i}>• {a.nama}: {a.actualQty} {a.satuan} (wajar: ~{a.expectedQty} {a.satuan} untuk {totalPMToday} PM)</div>
                ))}
                <div style={{ marginTop: 6, fontSize: 11 }}>PO masih bisa disimpan, namun harap pastikan kebutuhan ini wajar.</div>
              </div>
            )}

            <div className="form-group" style={{ marginTop: 8 }}>
              <label className="form-label">Catatan</label>
              <input className="form-control" placeholder="Opsional"
                value={form.catatan} onChange={e => setForm({ ...form, catatan: e.target.value })} />
            </div>

            <button className="btn btn-primary" style={{ width: "100%", marginTop: 12 }}
              disabled={saving || aiLoading || Object.values(cart).filter(item => Number(item.qty) > 0).length === 0 || hasHardBlock || budgetExceeded}
              onClick={handleSave}>
              {saving ? "Menyimpan..." : hasHardBlock ? "🚫 Tidak Dapat Disimpan" : budgetExceeded ? "⛔ Melebihi Limit" : "✔ Simpan PO"}
            </button>
          </div>
        </div>
      </div>

      {/* Panel Detail Tren (slide-in) */}
      {selectedTren && (
        <>
          <div onClick={() => setSelectedTren(null)} style={{
            position: "fixed", inset: 0, background: "rgba(0,0,0,0.25)", zIndex: 899,
          }} />
          <TrenPanel nama={selectedTren} onClose={() => setSelectedTren(null)} />
        </>
      )}
    </div>
  );
}

CreatePO.title = "Buat PO Manual";
CreatePO.subtitle = "Pesanan harian dari katalog dengan kontrol pagu";
