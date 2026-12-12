import { useState, useEffect } from "react";
import { useRouter } from "next/router";
import Link from "next/link";
import { belanjaApi } from "@/lib/api";
import { formatRupiah } from "@/components/Layout";
import { useCurrentUser } from "@/lib/useCurrentUser";

function formatDate(d) {
  if (!d) return "—";
  return new Date(d + "T00:00").toLocaleDateString("id-ID", { day: "2-digit", month: "short", year: "numeric" });
}

const STATUS_COLOR = {
  draft: { bg: "#f1f5f9", text: "#475569", label: "📝 Draft" },
  lunas: { bg: "rgba(16,185,129,0.1)", text: "#059669", label: "✅ Lunas" },
  sebagian: { bg: "rgba(245,158,11,0.1)", text: "#b45309", label: "⏳ Sebagian" },
};

export default function BelanjaDetail() {
  const user = useCurrentUser();
  const router = useRouter();
  const { id } = router.query;
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [editingEstimateId, setEditingEstimateId] = useState(null);
  const [estimateForm, setEstimateForm] = useState({ qty: "", harga_satuan: "" });
  const [savingEstimate, setSavingEstimate] = useState(false);

  useEffect(() => {
    if (!id) return;
    belanjaApi.get(id)
      .then(r => setData(r.data))
      .catch(() => setError("Gagal memuat data"))
      .finally(() => setLoading(false));
  }, [id]);

  const handleBayar = async () => {
    if (!confirm("Tandai transaksi ini sebagai lunas?")) return;
    try {
      await belanjaApi.bayar(id);
      const r = await belanjaApi.get(id);
      setData(r.data);
    } catch (e) {
      setError(e.response?.data?.detail || "Gagal");
    }
  };

  const handleDelete = async () => {
    const message = data?.is_estimasi
      ? "Hapus estimasi rencana ini? PO terkait akan diperbarui setelah estimasi dihapus."
      : "Hapus transaksi ini?";
    if (!confirm(message)) return;
    try {
      await belanjaApi.delete(id);
      router.push("/belanja");
    } catch (e) {
      setError(e.response?.data?.detail || "Gagal menghapus");
    }
  };

  const handleSaveEstimate = async (detailId) => {
    const qty = Number(estimateForm.qty);
    const hargaSatuan = Number(estimateForm.harga_satuan);
    if (!Number.isFinite(qty) || qty < 0 || !Number.isFinite(hargaSatuan) || hargaSatuan < 0) {
      setError("Qty dan harga rencana harus berupa angka nol atau lebih");
      return;
    }
    setSavingEstimate(true);
    try {
      await belanjaApi.updateEstimate(id, {
        details: [{ detail_id: detailId, qty, harga_satuan: hargaSatuan }],
      });
      const r = await belanjaApi.get(id);
      setData(r.data);
      setEditingEstimateId(null);
      setError("");
    } catch (e) {
      setError(e.response?.data?.detail || "Gagal menyimpan perubahan estimasi");
    } finally {
      setSavingEstimate(false);
    }
  };

  if (loading) return <div className="card" style={{ padding: 40, textAlign: "center" }}><div className="spinner" style={{ width: 32, height: 32, margin: "auto" }} /></div>;
  if (!data) return error ? <div className="alert alert-error">{error}</div> : null;

  const sc = STATUS_COLOR[data.status] || STATUS_COLOR.draft;
  const isEstimate = data.is_estimasi;
  const canEditEstimate = ["admin", "super_admin"].includes(user?.role);

  return (
    <div>
      {error && <div className="alert alert-error" style={{ marginBottom: 16 }}>{error}</div>}
      <div className="page-header">
        <div>
          <h1 className="page-title">🛒 {data.nomor_transaksi}</h1>
          <div style={{ display: "flex", gap: 8, alignItems: "center", marginTop: 4 }}>
            <span style={{ padding: "3px 10px", borderRadius: 99, fontSize: 12, fontWeight: 700, background: sc.bg, color: sc.text }}>{sc.label}</span>
            {isEstimate && (
              <span style={{ padding: "3px 10px", borderRadius: 99, fontSize: 12, fontWeight: 700, background: "#fff7ed", color: "#b45309" }}>
                ESTIMASI · BELUM DIBELI
              </span>
            )}
            <span style={{ color: "var(--color-muted)", fontSize: 13 }}>📅 {formatDate(data.tanggal_belanja)}</span>
            {data.supplier_nama && <span style={{ color: "var(--color-muted)", fontSize: 13 }}>🏭 {data.supplier_nama}</span>}
          </div>
        </div>
        <div style={{ display: "flex", gap: 8 }}>
          {isEstimate && data.auto_po_id && (
            <Link href={`/po/${data.auto_po_id}#supplier-receipts`} className="btn btn-primary">Catat nota aktual di PO</Link>
          )}
          {!isEstimate && user?.role !== "auditor" && <Link href={`/belanja/edit/${id}`} className="btn btn-ghost" style={{ color: "#4f46e5", border: "1px solid #e0e7ff" }}>✏️ Edit</Link>}
          {!isEstimate && data.status === "draft" && !["auditor", "admin_koperasi"].includes(user?.role) && (
            <button className="btn btn-success" onClick={handleBayar}>✓ Tandai Lunas</button>
          )}
          {!["auditor", "admin_koperasi"].includes(user?.role) && (
            <button className="btn btn-ghost" style={{ color: "#ef4444" }} onClick={handleDelete}>🗑️ Hapus</button>
          )}
          <Link href="/belanja" className="btn btn-ghost">← Daftar Belanja</Link>
        </div>
      </div>

      {isEstimate && (
        <div className="alert alert-warning" style={{ marginBottom: 16 }}>
          Ini adalah nilai rencana dari PO, bukan pembelian aktual. Sesuaikan qty atau harga jika nilai PO tidak wajar; perubahan akan memperbarui estimasi dan PO, tetapi belum menjadi belanja aktual sampai nota supplier dicatat dan dikonfirmasi.
        </div>
      )}

      {/* Summary Cards */}
      <div style={{ display: "grid", gridTemplateColumns: "repeat(4, 1fr)", gap: 12, marginBottom: 20 }}>
        {[
          { label: isEstimate ? "Estimasi Belanja (Rencana)" : "Total Belanja Aktual", value: formatRupiah(data.total), color: "var(--color-primary)", icon: "💰" },
          { label: "Jumlah Item", value: `${data.details?.length || 0} item`, color: "#374151", icon: "📦" },
          { label: "Supplier", value: data.supplier_nama || "—", color: "#374151", icon: "🏭" },
          { label: "Status Hutang", value: data.hutang_id ? "Terkonsolidasi" : "Belum", color: data.hutang_id ? "#059669" : "#f59e0b", icon: "🔗" },
        ].map(c => (
          <div key={c.label} className="card" style={{ padding: "12px 16px" }}>
            <div style={{ fontSize: 11, fontWeight: 700, color: "var(--color-muted)" }}>{c.icon} {c.label}</div>
            <div style={{ fontSize: 17, fontWeight: 800, color: c.color, marginTop: 4 }}>{c.value}</div>
          </div>
        ))}
      </div>

      {/* Detail Items */}
      <div className="card">
        <div className="card-title" style={{ marginBottom: 16 }}>
          📦 {isEstimate ? "Item Rencana & Alokasi PO" : "Detail Item & Alokasi PO"}
        </div>
        {data.details?.map((d, idx) => {
          const totalAlokasiQty = d.alokasi?.reduce((s, a) => s + a.qty_alokasi, 0) || 0;
          const hasUnitConversion = d.alokasi?.some(a => (
            a.po_detail_id
            && a.satuan_po
            && d.satuan
            && a.satuan_po.trim().toLocaleLowerCase() !== d.satuan.trim().toLocaleLowerCase()
          ));
          const sisaQty = hasUnitConversion ? null : d.qty_beli - totalAlokasiQty;
          return (
            <div key={d.id} style={{
              border: "1px solid var(--color-border)", borderRadius: 10, marginBottom: 12,
              overflow: "hidden",
            }}>
              {/* Item Header */}
              <div style={{
                padding: "12px 16px", background: "#f8fafc",
                display: "flex", justifyContent: "space-between", alignItems: "center"
              }}>
                <div>
                  <span style={{ fontWeight: 700, fontSize: 14 }}>{d.nama_item}</span>
                  <span style={{ color: "var(--color-muted)", fontSize: 12, marginLeft: 8 }}>
                    {isEstimate ? "Rencana: " : ""}{d.qty_beli} {d.satuan} × {formatRupiah(d.harga_satuan)}
                  </span>
                </div>
                <div style={{ textAlign: "right" }}>
                  <div style={{ fontWeight: 800, fontSize: 16 }} className="rupiah">{formatRupiah(d.subtotal)}</div>
                  {d.alokasi?.length > 0 && (
                    <div style={{ fontSize: 11, color: sisaQty > 0 ? "#f59e0b" : "#22c55e", marginTop: 2 }}>
                      {hasUnitConversion
                        ? "✓ Nota dikonversi ke satuan PO"
                        : sisaQty > 0
                        ? `⚠️ ${sisaQty} ${d.satuan} belum dialokasi`
                        : `✓ Semua ${isEstimate ? "rencana " : ""}dialokasi ke ${d.alokasi.length} PO`}
                    </div>
                  )}
                  {isEstimate && canEditEstimate && editingEstimateId !== d.id && (
                    <button
                      type="button"
                      className="btn btn-ghost btn-sm"
                      style={{ marginTop: 6, color: "#4f46e5" }}
                      onClick={() => {
                        setEditingEstimateId(d.id);
                        setEstimateForm({ qty: String(d.qty_beli), harga_satuan: String(d.harga_satuan) });
                      }}
                    >
                      ✏️ Sesuaikan
                    </button>
                  )}
                </div>
              </div>

              {isEstimate && canEditEstimate && editingEstimateId === d.id && (
                <div style={{ padding: "12px 16px", display: "flex", gap: 12, alignItems: "end", flexWrap: "wrap" }}>
                  <label style={{ fontSize: 12, fontWeight: 700 }}>
                    Qty rencana
                    <input
                      className="form-control"
                      type="number"
                      min="0"
                      step="0.001"
                      value={estimateForm.qty}
                      onChange={e => setEstimateForm(current => ({ ...current, qty: e.target.value }))}
                      style={{ marginTop: 4, width: 140 }}
                    />
                  </label>
                  <label style={{ fontSize: 12, fontWeight: 700 }}>
                    Harga per satuan
                    <input
                      className="form-control"
                      type="number"
                      min="0"
                      step="0.01"
                      value={estimateForm.harga_satuan}
                      onChange={e => setEstimateForm(current => ({ ...current, harga_satuan: e.target.value }))}
                      style={{ marginTop: 4, width: 180 }}
                    />
                  </label>
                  <button
                    type="button"
                    className="btn btn-primary"
                    disabled={savingEstimate}
                    onClick={() => handleSaveEstimate(d.id)}
                  >
                    {savingEstimate ? "Menyimpan..." : "Simpan & perbarui PO"}
                  </button>
                  <button
                    type="button"
                    className="btn btn-ghost"
                    disabled={savingEstimate}
                    onClick={() => setEditingEstimateId(null)}
                  >
                    Batal
                  </button>
                </div>
              )}

              {/* Alokasi table */}
              {d.alokasi?.length > 0 ? (
                <table style={{ width: "100%", fontSize: 12, borderCollapse: "collapse" }}>
                  <thead>
                    <tr style={{ background: "rgba(99,102,241,0.06)" }}>
                      <th style={{ padding: "6px 16px", textAlign: "left", color: "#6366f1" }}>Nomor PO</th>
                      <th style={{ padding: "6px 16px", textAlign: "left", color: "#6366f1" }}>Tanggal PO</th>
                      <th style={{ padding: "6px 16px", textAlign: "left", color: "#6366f1" }}>Dapur</th>
                      <th style={{ padding: "6px 16px", textAlign: "right", color: "#6366f1" }}>{isEstimate ? "Qty Rencana" : "Qty Alokasi"}</th>
                      <th style={{ padding: "6px 16px", textAlign: "right", color: "#6366f1" }}>Subtotal</th>
                      <th style={{ padding: "6px 16px", textAlign: "center", color: "#6366f1" }}>Aksi</th>
                    </tr>
                  </thead>
                  <tbody>
                    {d.alokasi.map((a, ai) => (
                      <tr key={ai} style={{ borderTop: "1px solid #f1f5f9" }}>
                        <td style={{ padding: "8px 16px" }}>
                          <Link href={`/po/${a.po_id}`} style={{ color: "#6366f1", fontWeight: 700, textDecoration: "none" }}>
                            {a.nomor_po}
                          </Link>
                        </td>
                        <td style={{ padding: "8px 16px", color: "var(--color-muted)" }}>{formatDate(a.tanggal_po)}</td>
                        <td style={{ padding: "8px 16px" }}>{a.dapur || "—"}</td>
                        <td style={{ padding: "8px 16px", textAlign: "right", fontWeight: 700 }}>{a.qty_alokasi} {a.satuan_po || d.satuan}</td>
                        <td style={{ padding: "8px 16px", textAlign: "right" }} className="rupiah">{formatRupiah(a.subtotal)}</td>
                        <td style={{ padding: "8px 16px", textAlign: "center" }}>
                          <Link href={`/po/${a.po_id}#supplier-receipts`} className="btn btn-ghost btn-sm" style={{ fontSize: 11 }}>
                            Cocokkan nota →
                          </Link>
                        </td>
                      </tr>
                    ))}
                    {sisaQty > 0 && (
                      <tr style={{ borderTop: "1px solid #f1f5f9", background: "rgba(245,158,11,0.04)" }}>
                        <td colSpan={3} style={{ padding: "6px 16px", color: "#92400e", fontSize: 12, fontStyle: "italic" }}>
                          ⚠️ Tidak teralokasi ke PO manapun
                        </td>
                        <td style={{ padding: "6px 16px", textAlign: "right", color: "#92400e", fontWeight: 700 }}>
                          {sisaQty} {d.satuan}
                        </td>
                        <td colSpan={2} style={{ padding: "6px 16px", textAlign: "right", color: "#92400e" }} className="rupiah">
                          {formatRupiah(sisaQty * d.harga_satuan)}
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
              ) : (
                <div style={{ padding: "10px 16px", fontSize: 12, color: "#94a3b8" }}>
                  Tidak ada alokasi ke PO — item dicatat sebagai pembelian bebas
                </div>
              )}
            </div>
          );
        })}

        {/* Total */}
        <div style={{ borderTop: "2px solid var(--color-border)", paddingTop: 12, display: "flex", justifyContent: "flex-end" }}>
          <div style={{ textAlign: "right" }}>
            <div style={{ fontSize: 12, color: "var(--color-muted)" }}>
              {isEstimate ? "Total Estimasi (Belum Dibeli)" : "Total Belanja Aktual"}
            </div>
            <div style={{ fontSize: 24, fontWeight: 900, color: "var(--color-primary)" }} className="rupiah">{formatRupiah(data.total)}</div>
          </div>
        </div>
      </div>

      {data.catatan && (
        <div className="card" style={{ marginTop: 16 }}>
          <div style={{ fontSize: 12, color: "var(--color-muted)", fontWeight: 700, marginBottom: 4 }}>📝 CATATAN</div>
          <div>{data.catatan}</div>
        </div>
      )}
    </div>
  );
}

BelanjaDetail.title = "Detail Belanja";
