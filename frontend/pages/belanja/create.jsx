import { useState, useEffect, useCallback, useRef } from "react";
import { useRouter } from "next/router";
import Link from "next/link";
import { belanjaApi, supplierApi, hargaApi, dapurApi, poApi, laporanApi } from "@/lib/api";
import { formatRupiah } from "@/components/Layout";

function formatDate(d) {
  if (!d) return "—";
  return new Date(d + "T00:00").toLocaleDateString("id-ID", { day: "2-digit", month: "short", year: "numeric" });
}

// Satu baris item belanja dengan auto-match PO
function ItemRow({ idx, item, onUpdate, onRemove, tanggal, dapurId, jenisPo, supplierList, defaultSupplierId, availablePos }) {
  const [matchResult, setMatchResult] = useState(null); // array PO yang match
  const [searching, setSearching] = useState(false);
  const [searchText, setSearchText] = useState(item.nama_item || "");
  const [suggestions, setSuggestions] = useState([]);
  const [showSug, setShowSug] = useState(false);
  const [extraPoId, setExtraPoId] = useState("");

  // Fetch matching POs when item_id is set
  useEffect(() => {
    if (!item.item_id) return;
    let active = true;
    Promise.resolve().then(() => {
      if (active) setSearching(true);
      return belanjaApi.matchPO(item.item_id, tanggal || undefined, dapurId || undefined, jenisPo || undefined);
    }).then(r => {
      if (active) setMatchResult(r.data);
    }).catch(() => {
      if (active) setMatchResult([]);
    }).finally(() => {
      if (active) setSearching(false);
    });
    return () => { active = false; };
  }, [item.item_id, tanggal, dapurId, jenisPo]);

  // Search item by name
  const handleSearchChange = useCallback(async (val) => {
    setSearchText(val);
    onUpdate(idx, { nama_item: val, item_id: null, alokasi: [] });
    if (val.length < 2) { setSuggestions([]); setMatchResult(null); return; }
    try {
      setSearching(true);
      const r = await belanjaApi.matchPOByName(val, tanggal || undefined, dapurId || undefined, jenisPo || undefined);
      setMatchResult(r.data); // Simpan hasil pencarian PO untuk ditampilkan di panel Alokasi
      
      // Unique by item_id untuk suggestion box
      const seen = new Set();
      const unique = r.data.filter(x => {
        if (!x.item_id || seen.has(x.item_id)) return false;
        seen.add(x.item_id); return true;
      });
      setSuggestions(unique);
      setShowSug(true);
    } catch { setSuggestions([]); setMatchResult([]); }
    finally { setSearching(false); }
  }, [idx, tanggal, dapurId, jenisPo, onUpdate]);

  const selectItem = (s) => {
    setSearchText(s.nama_item);
    onUpdate(idx, {
      item_id: s.item_id,
      nama_item: s.nama_item,
      satuan: s.satuan,
      harga_satuan: s.harga_satuan_po || 0,
    });
    setShowSug(false);
  };

  // Auto-distribute qty to POs FIFO
  const autoAlokasi = (pos, qtyBeli) => {
    if (!pos || !qtyBeli) return [];
    let remaining = qtyBeli;
    const result = [];
    for (const p of pos) {
      if (remaining <= 0) break;
      const take = Math.min(remaining, p.qty_sisa);
      if (take > 0) {
        result.push({ po_detail_id: p.po_detail_id, po_id: p.po_id, qty_alokasi: take, nomor_po: p.nomor_po, dapur: p.dapur });
        remaining -= take;
      }
    }
    return result;
  };

  const handleQtyChange = (val) => {
    let remaining = Math.max(Number(val) || 0, 0);
    const alokasi = (item.alokasi || []).map(allocation => {
      const currentQty = Math.max(Number(allocation.qty_alokasi) || 0, 0);
      const qty = Math.min(currentQty, remaining);
      remaining -= qty;
      return { ...allocation, qty_alokasi: qty };
    });
    onUpdate(idx, { qty_beli: val, alokasi });
  };

  const togglePOCheckbox = (poItem, checked) => {
    const currentAlokasi = item.alokasi || [];
    if (checked) {
      const allocatedTotal = currentAlokasi.reduce((s, a) => s + (parseFloat(a.qty_alokasi) || 0), 0);
      const qtyBeli = parseFloat(item.qty_beli) || 0;
      
      const sisaKebutuhan = Math.max(qtyBeli - allocatedTotal, 0);
      const takeQty = Math.min(sisaKebutuhan, parseFloat(poItem.qty_sisa) || 0);

      const newEntry = {
        po_detail_id: poItem.po_detail_id,
        po_id: poItem.po_id,
        nomor_po: poItem.nomor_po,
        dapur: poItem.dapur,
        qty_alokasi: takeQty > 0 ? takeQty : 0,
      };
      onUpdate(idx, { alokasi: [...currentAlokasi, newEntry] });
    } else {
      const newAlokasi = currentAlokasi.filter(a => a.po_detail_id !== poItem.po_detail_id);
      onUpdate(idx, { alokasi: newAlokasi });
    }
  };

  const updateAlokasiQty = (poDetailId, val) => {
    const currentAlokasi = item.alokasi || [];
    const newAlokasi = currentAlokasi.map(a => {
      if (a.po_detail_id === poDetailId) {
        return { ...a, qty_alokasi: val };
      }
      return a;
    });
    onUpdate(idx, { alokasi: newAlokasi });
  };

  const handleAutoAlokasi = () => {
    if (!matchResult) return;
    const alokasi = autoAlokasi(matchResult, parseFloat(item.qty_beli) || 0);
    onUpdate(idx, { alokasi });
  };

  const addExtraAllocation = () => {
    const po = availablePos.find(option => String(option.id) === String(extraPoId));
    const qty = Math.max(sisaAlokasi, 0);
    if (!po || qty <= 0) return;
    onUpdate(idx, {
      alokasi: [...(item.alokasi || []), {
        po_id: po.id,
        po_detail_id: null,
        qty_alokasi: qty,
        nomor_po: po.nomor_po,
        dapur: po.dapur,
        tambahan: true,
      }],
    });
    setExtraPoId("");
  };

  const updateExtraAllocation = (allocationIdx, patch) => {
    const newAllocations = [...(item.alokasi || [])];
    newAllocations[allocationIdx] = { ...newAllocations[allocationIdx], ...patch };
    onUpdate(idx, { alokasi: newAllocations });
  };

  const removeExtraAllocation = (allocationIdx) => {
    onUpdate(idx, { alokasi: (item.alokasi || []).filter((_, index) => index !== allocationIdx) });
  };

  const subtotal = (parseFloat(item.qty_beli) || 0) * (parseFloat(item.harga_satuan) || 0);
  const totalAlokasi = (item.alokasi || []).reduce((s, a) => s + (parseFloat(a.qty_alokasi) || 0), 0);
  const sisaAlokasi = Math.round(((parseFloat(item.qty_beli) || 0) - totalAlokasi) * 1000) / 1000;

  return (
    <div style={{
      border: "1px solid var(--color-border)", borderRadius: 12, padding: "14px 16px",
      background: "white", marginBottom: 12,
      borderLeft: `4px solid ${matchResult && matchResult.length > 0 ? "#22c55e" : matchResult ? "#f59e0b" : "#e2e8f0"}`
    }}>
      <div style={{ display: "flex", gap: 10, alignItems: "flex-start", marginBottom: 10 }}>
        <span style={{ fontWeight: 700, fontSize: 12, color: "var(--color-muted)", padding: "6px 0", minWidth: 20 }}>{idx + 1}</span>

        {/* Item name / search */}
        <div style={{ flex: 2, position: "relative" }}>
          <label style={{ fontSize: 11, fontWeight: 700, color: "var(--color-muted)", display: "block", marginBottom: 3 }}>Nama Item</label>
          <input
            className="form-control"
            placeholder="Ketik nama item..."
            value={searchText}
            onChange={e => handleSearchChange(e.target.value)}
            onBlur={() => setTimeout(() => setShowSug(false), 200)}
            onFocus={() => suggestions.length > 0 && setShowSug(true)}
          />
          {showSug && suggestions.length > 0 && (
            <div style={{
              position: "absolute", top: "100%", left: 0, right: 0, background: "white",
              border: "1px solid var(--color-border)", borderRadius: 8, zIndex: 100,
              boxShadow: "0 8px 24px rgba(0,0,0,0.12)", maxHeight: 200, overflowY: "auto",
            }}>
              {suggestions.map((s, i) => (
                <div key={i} onClick={() => selectItem(s)} style={{
                  padding: "8px 12px", cursor: "pointer", fontSize: 13, borderBottom: "1px solid #f1f5f9"
                }}
                  className="hover-bg">
                  <div style={{ fontWeight: 700 }}>{s.nama_item}</div>
                  <div style={{ fontSize: 11, color: "var(--color-muted)" }}>
                    PO: {s.nomor_po} | Sisa: {s.qty_sisa} {s.satuan} | Dapur: {s.dapur}
                  </div>
                </div>
              ))}
            </div>
          )}
          <div style={{ marginTop: 6 }}>
            <select
              className="form-control"
              aria-label={`Supplier item ${idx + 1}`}
              value={item.supplier_id || ""}
              onChange={e => onUpdate(idx, { supplier_id: e.target.value || null })}
            >
              <option value="">Ikuti supplier transaksi{defaultSupplierId ? "" : " (belum dipilih)"}</option>
              {supplierList.map(s => <option key={s.id} value={s.id}>{s.nama}</option>)}
            </select>
          </div>
        </div>

        {/* Qty */}
        <div style={{ width: 90 }}>
          <label style={{ fontSize: 11, fontWeight: 700, color: "var(--color-muted)", display: "block", marginBottom: 3 }}>Qty Beli Aktual</label>
          <input className="form-control" type="number" min="0" step="0.001"
            value={item.qty_beli} onChange={e => handleQtyChange(e.target.value)} />
        </div>

        {/* Satuan */}
        <div style={{ width: 80 }}>
          <label style={{ fontSize: 11, fontWeight: 700, color: "var(--color-muted)", display: "block", marginBottom: 3 }}>Satuan</label>
          <input className="form-control" value={item.satuan || ""} onChange={e => onUpdate(idx, { satuan: e.target.value })} />
        </div>

        {/* Harga */}
        <div style={{ width: 130 }}>
          <label style={{ fontSize: 11, fontWeight: 700, color: "var(--color-muted)", display: "block", marginBottom: 3 }}>Harga Beli/Satuan</label>
          <input className="form-control" type="number" min="0"
            value={item.harga_satuan} onChange={e => onUpdate(idx, { harga_satuan: e.target.value })} />
        </div>

        {/* Subtotal */}
        <div style={{ width: 120, textAlign: "right" }}>
          <label style={{ fontSize: 11, fontWeight: 700, color: "var(--color-muted)", display: "block", marginBottom: 3 }}>Subtotal</label>
          <div style={{ fontWeight: 700, fontSize: 15, padding: "8px 0" }} className="rupiah">{formatRupiah(subtotal)}</div>
        </div>

        <button className="btn btn-ghost btn-sm" style={{ marginTop: 18, color: "#ef4444", flexShrink: 0 }} onClick={() => onRemove(idx)}>🗑️</button>
      </div>

      {/* PO Alokasi section */}
      <div style={{ marginLeft: 28, borderTop: "1px solid #f1f5f9", paddingTop: 10 }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 6 }}>
          <div style={{ fontSize: 11, fontWeight: 700, color: "var(--color-muted)" }}>
            📦 ALOKASI KE PO
            {searching && <span style={{ marginLeft: 8 }}>⏳ Mencari PO...</span>}
            {matchResult !== null && !searching && (
              <span style={{ marginLeft: 8, color: matchResult.length ? "#22c55e" : "#f59e0b" }}>
                {matchResult.length ? `✓ ${matchResult.length} PO ditemukan` : "⚠️ Tidak ada PO yang cocok"}
              </span>
            )}
          </div>
          <div style={{ display: "flex", gap: 8, alignItems: "center", fontSize: 12 }}>
            {totalAlokasi === 0 && parseFloat(item.qty_beli) > 0 && (
              <span style={{ color: "#059669", fontWeight: 600 }}>✓ Belanja manual tanpa alokasi PO</span>
            )}
            {sisaAlokasi !== 0 && totalAlokasi > 0 && parseFloat(item.qty_beli) > 0 && (
              <span style={{ color: sisaAlokasi > 0 ? "#f59e0b" : "#ef4444", fontWeight: 600 }}>
                {sisaAlokasi > 0 ? `⚠️ Sisa ${sisaAlokasi} belum dialokasi` : `❌ Kelebihan alokasi ${Math.abs(sisaAlokasi)}`}
              </span>
            )}
          </div>
        </div>

        {(item.alokasi || []).length === 0 && (
          <div style={{ fontSize: 12, color: "#94a3b8", fontStyle: "italic", marginBottom: 6 }}>Belum ada alokasi PO.</div>
        )}

        {(item.alokasi || []).filter(allocation => allocation.tambahan || !allocation.po_detail_id).map(allocation => {
          const allocationIdx = item.alokasi.indexOf(allocation);
          return (
          <div key={`extra-${allocationIdx}`} style={{ display: "flex", justifyContent: "space-between", padding: "6px 10px", marginBottom: 4, background: "#fff7ed", border: "1px solid #fed7aa", borderRadius: 6, fontSize: 12 }}>
            <span>Tambahan ke PO <strong>{allocation.nomor_po || allocation.po_id}</strong> · {allocation.dapur || "Dapur tidak tersedia"}</span>
            <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
              <input aria-label="Qty alokasi tambahan" type="number" min="0.001" step="0.001" style={{ width: 90 }} value={allocation.qty_alokasi}
                onChange={e => updateExtraAllocation(allocationIdx, { qty_alokasi: e.target.value })} />
              <span>{item.satuan}</span>
              <button type="button" className="btn btn-ghost btn-sm" onClick={() => removeExtraAllocation(allocationIdx)}>Hapus</button>
            </div>
          </div>
        )})}

        {sisaAlokasi > 0 && totalAlokasi > 0 && availablePos.length > 0 && (
          <div style={{ display: "flex", gap: 8, alignItems: "center", margin: "8px 0", padding: 8, background: "#fff7ed", borderRadius: 6, fontSize: 12 }}>
            <span style={{ flex: 1 }}>Item di luar daftar rencana tetap harus ditautkan ke PO sumber.</span>
            <select className="form-control" style={{ maxWidth: 250 }} value={extraPoId} onChange={e => setExtraPoId(e.target.value)}>
              <option value="">Pilih PO sumber</option>
              {availablePos.map(po => <option key={po.id} value={po.id}>{po.nomor_po} · {po.dapur}</option>)}
            </select>
            <button type="button" className="btn btn-ghost btn-sm" disabled={!extraPoId} onClick={addExtraAllocation}>
              Alokasikan sisa
            </button>
          </div>
        )}

        {/* Available POs with Checkboxes */}
        {matchResult && matchResult.length > 0 && (
          <div style={{ marginTop: 6, background: "#f8fafc", borderRadius: 8, padding: 10, border: "1px solid var(--color-border)" }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 8 }}>
              <div style={{ fontSize: 11, color: "var(--color-muted)", fontWeight: 700 }}>
                📋 PILIH PO UNTUK ALOKASI ({matchResult.length} PO TERSEDIA):
              </div>
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                style={{ fontSize: 11, padding: "2px 8px", color: "var(--color-primary)" }}
                onClick={handleAutoAlokasi}
              >
                ⚡ Auto Alokasi (Prioritas Tgl PO)
              </button>
            </div>
            <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
              {matchResult.map(p => {
                const isChecked = (item.alokasi || []).some(a => a.po_detail_id === p.po_detail_id);
                const currentAlok = (item.alokasi || []).find(a => a.po_detail_id === p.po_detail_id);

                return (
                  <div
                    key={p.po_detail_id}
                    style={{
                      display: "flex", alignItems: "center", justifyContent: "space-between",
                      padding: "8px 10px", borderRadius: 6,
                      background: isChecked ? "rgba(99,102,241,0.06)" : "white",
                      border: `1px solid ${isChecked ? "#6366f1" : "#e2e8f0"}`,
                      fontSize: 12,
                    }}
                  >
                    <label style={{ display: "flex", alignItems: "center", gap: 8, cursor: "pointer", flex: 1, margin: 0 }}>
                      <input
                        type="checkbox"
                        checked={isChecked}
                        onChange={(e) => togglePOCheckbox(p, e.target.checked)}
                        style={{ width: 16, height: 16, cursor: "pointer", accentColor: "#6366f1" }}
                      />
                      <div>
                        <span style={{ fontWeight: 700 }}>{p.nomor_po}</span>
                        <span style={{ color: "var(--color-muted)", margin: "0 6px" }}>·</span>
                        <span style={{ fontWeight: 600 }}>{p.dapur}</span>
                        <span style={{ color: "var(--color-muted)", margin: "0 6px" }}>·</span>
                        <span style={{ color: "var(--color-muted)", fontSize: 11 }}>Tgl PO: {formatDate(p.tanggal_po)}</span>
                        {p.is_belum_terlewat ? (
                          <span style={{ marginLeft: 8, padding: "2px 8px", borderRadius: 99, background: "rgba(34,197,94,0.12)", color: "#166534", fontSize: 10, fontWeight: 700 }}>
                            🟢 Belum Terlewat
                          </span>
                        ) : (
                          <span style={{ marginLeft: 8, padding: "2px 8px", borderRadius: 99, background: "#f1f5f9", color: "#64748b", fontSize: 10 }}>
                            ⚪ Terlewat
                          </span>
                        )}
                      </div>
                    </label>

                    <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                      <span style={{ fontSize: 11, color: "var(--color-muted)" }}>Sisa PO: <strong>{p.qty_sisa}</strong> {p.satuan}</span>
                      {isChecked && (
                        <div style={{ display: "flex", alignItems: "center", gap: 4 }}>
                          <span style={{ fontSize: 11, fontWeight: 600, color: "#4f46e5" }}>Qty Alokasi:</span>
                          <input
                            type="number" min="0.001" max={p.qty_sisa} step="0.001"
                            style={{ width: 80, padding: "3px 6px", border: "1.5px solid #6366f1", borderRadius: 4, fontSize: 12, fontWeight: 700, textAlign: "right" }}
                            value={currentAlok?.qty_alokasi ?? ""}
                            onChange={(e) => updateAlokasiQty(p.po_detail_id, e.target.value)}
                          />
                        </div>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

export default function BelanjaCreate() {
  const router = useRouter();
  const [supplierList, setSupplierList] = useState([]);
  const [dapurList, setDapurList] = useState([]);
  const [availablePos, setAvailablePos] = useState([]);
  const [singlePOMode, setSinglePOMode] = useState(false);
  const [singlePOId, setSinglePOId] = useState("");
  const [loadingSinglePO, setLoadingSinglePO] = useState(false);
  const singlePORequestRef = useRef(0);
  const [reportedPeriod, setReportedPeriod] = useState(null);
  const queryValue = (key) => {
    const value = router.query[key];
    return Array.isArray(value) ? value[0] : value;
  };
  const transferMutasiId = router.isReady ? queryValue("mutasi_id") : "";
  const transferDate = router.isReady ? queryValue("tanggal_belanja") || "" : "";
  const transferSupplierId = router.isReady ? queryValue("supplier_id") || "" : "";
  const transferAmount = router.isReady ? Number(queryValue("jumlah_transfer")) || 0 : 0;
  const transferContext = transferMutasiId ? {
    mutasi_id: Number(transferMutasiId),
    tanggal: transferDate,
    jumlah: transferAmount,
  } : null;
  const [form, setForm] = useState({
    tanggal_belanja: new Date().toISOString().slice(0, 10),
    supplier_id: "",
    supplier_nama: "",
    rekening_manual: "",
    nama_bank_manual: "",
    dapur_id_alokasi: "",
    jenis_po_alokasi: "bahan_baku",
    is_lunas: true,
    catatan: "",
  });
  const [items, setItems] = useState([
    { nama_item: "", item_id: null, satuan: "", qty_beli: "", harga_satuan: "", alokasi: [] }
  ]);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  // ─── Import dari Invoice ─────────────────────────────────────────────
  const [showImportModal, setShowImportModal] = useState(false);
  const [invoiceList, setInvoiceList] = useState([]);
  const [invoiceLoading, setInvoiceLoading] = useState(false);
  const [selectedInvoice, setSelectedInvoice] = useState(null);
  const [selectedItems, setSelectedItems] = useState({}); // { invoice_detail_id: true/false }

  const loadInvoiceItems = async () => {
    setInvoiceLoading(true);
    try {
      const params = {};
      if (form.dapur_id_alokasi) params.dapur_id = form.dapur_id_alokasi;
      if (form.jenis_po_alokasi) params.jenis_po = form.jenis_po_alokasi;
      const r = await belanjaApi.getInvoiceItems(params);
      setInvoiceList(r.data);
    } catch { setInvoiceList([]); }
    finally { setInvoiceLoading(false); }
  };

  const openImportModal = () => {
    setShowImportModal(true);
    setSelectedInvoice(null);
    setSelectedItems({});
    loadInvoiceItems();
  };

  const toggleItemSelect = (detailId, checked) => {
    setSelectedItems(prev => ({ ...prev, [detailId]: checked }));
  };

  const handleImport = () => {
    if (!selectedInvoice) return;
    const toImport = selectedInvoice.items.filter(it => selectedItems[it.invoice_detail_id]);
    if (!toImport.length) { alert("Pilih minimal 1 item untuk diimport"); return; }

    const newItems = toImport.map(it => {
      const qty = it.po_detail_id
        ? Math.min(Number(it.qty) || 0, Number(it.qty_sisa) || 0)
        : Number(it.qty) || 0;
      return {
        nama_item: it.nama_item,
        item_id: null,
        satuan: it.satuan || "",
        qty_beli: String(qty),
        harga_satuan: it.harga_beli > 0 ? String(it.harga_beli) : "",
        alokasi: it.po_id ? [{
          ...(it.po_detail_id ? { po_detail_id: it.po_detail_id } : { tambahan: true }),
          po_id: it.po_id,
          nomor_po: selectedInvoice.nomor_po || it.nomor_po,
          dapur: it.dapur,
          qty_alokasi: qty,
        }] : [],
      };
    });

    // Tambahkan ke items yang sudah ada (yang kosong) atau ganti
    const existingEmpty = items.filter(it => !it.nama_item);
    const existingFilled = items.filter(it => it.nama_item);
    setItems([...existingFilled, ...newItems, ...(existingEmpty.length > 0 && newItems.length > 0 ? [] : existingEmpty)]);
    setShowImportModal(false);
    setSelectedInvoice(null);
    setSelectedItems({});
  };


  useEffect(() => {
    supplierApi.list({ is_active: true }).then(r => setSupplierList(r.data)).catch(() => {});
    dapurApi.list({ is_active: true }).then(r => setDapurList(r.data)).catch(() => {});
    if (!router.isReady) return;
    if (transferMutasiId) {
      let active = true;
      Promise.resolve().then(() => {
        if (!active) return;
        setForm(previous => ({
          ...previous,
          tanggal_belanja: transferDate || previous.tanggal_belanja,
          supplier_id: transferSupplierId,
          is_lunas: false,
          catatan: `Nota dibuat dari mutasi kas #${transferMutasiId}`,
        }));
        setItems([{ nama_item: "", item_id: null, satuan: "", qty_beli: "", harga_satuan: "", alokasi: [] }]);
      });
      return () => { active = false; };
    }

    let active = true;
    try {
      const draft = localStorage.getItem("belanja_draft");
      if (draft) {
        const parsed = JSON.parse(draft);
        Promise.resolve().then(() => {
          if (!active) return;
          if (parsed.form) setForm(parsed.form);
          if (parsed.items) setItems(parsed.items);
        });
      }
    } catch (e) {
      console.error("Gagal load draft", e);
    }
    return () => { active = false; };
  }, [router.isReady, transferMutasiId, transferDate, transferSupplierId]);

  useEffect(() => {
    if (!transferContext?.tanggal) return undefined;
    let active = true;
    laporanApi.periodStatus(transferContext.tanggal.slice(0, 7))
      .then(response => {
        if (active) setReportedPeriod(response.data);
      })
      .catch(requestError => {
        if (active) setError(requestError.response?.data?.detail || "Gagal memeriksa status laporan periode.");
      });
    return () => { active = false; };
  }, [transferContext?.tanggal]);

  useEffect(() => {
    belanjaApi.availablePOs({
      ...(form.dapur_id_alokasi ? { dapur_id: form.dapur_id_alokasi } : {}),
      ...(form.jenis_po_alokasi ? { jenis_po: form.jenis_po_alokasi } : {}),
    }).then(r => setAvailablePos(r.data)).catch(() => setAvailablePos([]));
  }, [form.dapur_id_alokasi, form.jenis_po_alokasi]);

  const updateItem = (idx, patch) => {
    setItems(prev => prev.map((it, i) => {
      if (i !== idx) return it;
      const updated = { ...it, ...patch };
      if (singlePOMode && patch.qty_beli !== undefined && updated.alokasi?.length === 1) {
        updated.alokasi = [{ ...updated.alokasi[0], qty_alokasi: patch.qty_beli }];
      }
      return updated;
    }));
  };
  const removeItem = (idx) => setItems(prev => prev.filter((_, i) => i !== idx));
  const addItem = () => setItems(prev => [...prev, { nama_item: "", item_id: null, satuan: "", qty_beli: "", harga_satuan: "", alokasi: [] }]);

  const selectSinglePO = async (poId) => {
    const requestId = ++singlePORequestRef.current;
    setSinglePOId(poId);
    if (!poId) {
      setItems([{ nama_item: "", item_id: null, satuan: "", qty_beli: "", harga_satuan: "", alokasi: [] }]);
      setLoadingSinglePO(false);
      return;
    }
    const selectedPO = availablePos.find(po => String(po.id) === String(poId));
    if (!selectedPO || selectedPO.status !== "draft") {
      setError("Mode ini hanya menerima PO draft. Untuk PO approved, masukkan nota dari halaman detail PO.");
      setSinglePOId("");
      return;
    }
    setLoadingSinglePO(true);
    setError("");
    try {
      const [poResponse, statusResponse] = await Promise.all([
        poApi.get(poId),
        poApi.belanjaStatus(poId),
      ]);
      if (requestId !== singlePORequestRef.current) return;
      const po = poResponse.data;
      const statusByDetail = new Map(statusResponse.data.map(status => [status.po_detail_id, status]));
      const selectedItems = (po.details || []).map(detail => {
        const status = statusByDetail.get(detail.id);
        const remainingQty = Math.max(Number(status?.qty_sisa ?? detail.qty), 0);
        return {
          nama_item: detail.nama_item_raw || detail.item?.nama_item || "",
          item_id: detail.item_id,
          supplier_id: detail.supplier_id || "",
          satuan: detail.satuan || "",
          qty_beli: String(remainingQty),
          harga_satuan: String(detail.harga_satuan || 0),
          alokasi: remainingQty > 0 ? [{
            po_detail_id: detail.id,
            po_id: po.id,
            nomor_po: po.nomor_po,
            dapur: po.dapur?.nama || selectedPO.dapur,
            qty_alokasi: remainingQty,
          }] : [],
        };
      }).filter(item => Number(item.qty_beli) > 0);
      if (!selectedItems.length) {
        setError("PO ini tidak memiliki qty tersisa untuk dialokasikan.");
        setSinglePOId("");
        return;
      }
      setForm(current => ({
        ...current,
        dapur_id_alokasi: String(po.dapur_id),
        jenis_po_alokasi: po.jenis_po || current.jenis_po_alokasi,
      }));
      const supplierIds = [...new Set(selectedItems.map(item => item.supplier_id).filter(Boolean))];
      setForm(current => ({
        ...current,
        supplier_id: supplierIds.length === 1 ? String(supplierIds[0]) : "",
        supplier_nama: "",
      }));
      setItems(selectedItems);
    } catch (requestError) {
      if (requestId !== singlePORequestRef.current) return;
      setError(requestError.response?.data?.detail || "Gagal memuat item dan sisa qty dari PO");
      setSinglePOId("");
    } finally {
      if (requestId === singlePORequestRef.current) setLoadingSinglePO(false);
    }
  };

  const total = items.reduce((s, it) => s + (parseFloat(it.qty_beli) || 0) * (parseFloat(it.harga_satuan) || 0), 0);
  const hasAllocationMismatch = items.some(it => {
    const qty = parseFloat(it.qty_beli) || 0;
    if (!it.nama_item || qty <= 0) return false;
    const allocated = (it.alokasi || []).reduce((sum, allocation) => sum + (parseFloat(allocation.qty_alokasi) || 0), 0);
    return allocated > 0 && Math.round(qty * 1000) !== Math.round(allocated * 1000);
  });
  const hasTransferAllocationMismatch = Boolean(transferContext) && items.some(it => {
    if (!it.nama_item) return false;
    const qty = parseFloat(it.qty_beli) || 0;
    const allocated = (it.alokasi || []).reduce(
      (sum, allocation) => sum + (parseFloat(allocation.qty_alokasi) || 0),
      0,
    );
    return qty <= 0 || Math.round(qty * 1000) !== Math.round(allocated * 1000);
  });

  const handleSave = async () => {
    setError("");
    if (loadingSinglePO) { setError("Tunggu sampai detail PO selesai dimuat."); return; }
    if (!form.tanggal_belanja) { setError("Tanggal belanja wajib diisi"); return; }
    const details = items.filter(it => it.nama_item && parseFloat(it.qty_beli) > 0);
    if (!details.length) { setError("Tambahkan minimal 1 item"); return; }
    if (hasAllocationMismatch) { setError("Alokasikan seluruh qty setiap item ke PO sebelum menyimpan."); return; }
    if (transferContext && !form.supplier_id) {
      setError("Pilih supplier terdaftar sebelum membuat nota dari transfer.");
      return;
    }
    if (transferContext && hasTransferAllocationMismatch) {
      setError("Setiap item dari transfer wajib dialokasikan penuh ke PO.");
      return;
    }
    if (transferContext && details.some(
      item => item.supplier_id && String(item.supplier_id) !== String(form.supplier_id),
    )) {
      setError("Supplier item harus sama dengan supplier transfer.");
      return;
    }

    setSaving(true);
    try {
      let finalCatatan = form.catatan;
      if (!form.supplier_id && form.rekening_manual) {
        finalCatatan = `${form.catatan || ""}\n[Rekening Supplier Manual: ${form.nama_bank_manual || "Bank"} - ${form.rekening_manual}]`.trim();
      }
      const payload = {
        tanggal_belanja: form.tanggal_belanja,
        supplier_id: form.supplier_id ? parseInt(form.supplier_id) : null,
        supplier_nama: !form.supplier_id ? form.supplier_nama : null,
        nama_bank_manual: !form.supplier_id ? form.nama_bank_manual : null,
        rekening_manual: !form.supplier_id ? form.rekening_manual : null,
        is_lunas: transferContext ? false : form.is_lunas,
        ...(transferContext ? { mutasi_id: transferContext.mutasi_id } : {}),
        catatan: finalCatatan,
        details: details.map(it => ({
          item_id: it.item_id,
          supplier_id: it.supplier_id ? parseInt(it.supplier_id) : null,
          nama_item: it.nama_item,
          satuan: it.satuan,
          qty_beli: parseFloat(it.qty_beli),
          harga_satuan: parseFloat(it.harga_satuan) || 0,
          alokasi: (it.alokasi || [])
            .filter(a => a.po_id && parseFloat(a.qty_alokasi) > 0)
            .map(a => ({
              ...(a.po_detail_id && !a.tambahan ? { po_detail_id: a.po_detail_id } : { tambahan: true }),
              po_id: a.po_id,
              qty_alokasi: parseFloat(a.qty_alokasi),
            })),
        })),
      };
      const r = await belanjaApi.create(payload);
      localStorage.removeItem("belanja_draft");
      if (r.data.transactions?.length > 1) {
        router.push("/belanja/");
      } else {
        router.push(`/belanja/${r.data.id}`);
      }
    } catch (e) {
      setError(e.response?.data?.detail || "Gagal menyimpan transaksi");
    } finally {
      setSaving(false);
    }
  };

  const handleSaveDraft = () => {
    try {
      localStorage.setItem("belanja_draft", JSON.stringify({ form, items }));
      alert("Draft berhasil disimpan sementara di perangkat ini.\nAnda bisa memuat ulang halaman ini tanpa kehilangan data.");
    } catch (e) {
      alert("Gagal menyimpan draft");
    }
  };

  const handleClearDraft = () => {
    if (confirm("Hapus draft dan ulangi pengisian dari awal?")) {
      localStorage.removeItem("belanja_draft");
      setForm({
        tanggal_belanja: new Date().toISOString().slice(0, 10),
        supplier_id: "", supplier_nama: "", rekening_manual: "", nama_bank_manual: "", dapur_id_alokasi: "", jenis_po_alokasi: "bahan_baku", is_lunas: true, catatan: "",
      });
      setSinglePOMode(false);
      setSinglePOId("");
      singlePORequestRef.current += 1;
      setLoadingSinglePO(false);
      setItems([{ nama_item: "", item_id: null, satuan: "", qty_beli: "", harga_satuan: "", alokasi: [] }]);
    }
  };

  return (
    <div>
      <div className="page-header">
        <div>
          <h1 className="page-title">🛒 Catat Belanja Baru</h1>
          <p className="page-subtitle">Input item yang dibeli — sistem akan otomatis mencocokkan ke PO</p>
        </div>
        <Link href="/belanja" className="btn btn-ghost">← Kembali</Link>
      </div>

      {error && <div className="alert alert-error" style={{ marginBottom: 16 }}>{error}</div>}

      {transferContext ? (
        <div className="alert alert-info" style={{ marginBottom: 16 }}>
          Nota dibuat dari mutasi #{transferContext.mutasi_id} sebesar {formatRupiah(transferContext.jumlah)}. Tanggal nota diprefill dari tanggal transfer; koreksi jika tanggal pada nota sebenarnya berbeda.
          Setiap item wajib dialokasikan penuh ke PO. Pembayaran transfer dicatat dan ditautkan saat nota disimpan.
          {reportedPeriod?.dilaporkan && (
            <div style={{ color: "#b91c1c", fontWeight: 700, marginTop: 6 }}>
              Peringatan: {reportedPeriod.bulan} sudah ditandai pernah dilaporkan/ditutup. Periksa dampak koreksi periode sebelum menyimpan.
            </div>
          )}
        </div>
      ) : (
        <div className="alert alert-info" style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, marginBottom: 16 }}>
          <span>
            Untuk belanja dari satu PO, gunakan halaman <Link href="/po">PO</Link> dan konfirmasi nota di detail PO.
            Form ini terutama untuk pembelian gabungan lintas PO.
          </span>
          <button className="btn btn-ghost btn-sm" onClick={() => {
            if (singlePOMode) {
              singlePORequestRef.current += 1;
              setLoadingSinglePO(false);
              setSinglePOMode(false);
              setSinglePOId("");
              return;
            }
            if (items.some(item => item.nama_item) && !confirm("Ganti daftar item saat ini dengan item dari PO draft?")) return;
            setItems([{ nama_item: "", item_id: null, satuan: "", qty_beli: "", harga_satuan: "", alokasi: [] }]);
            singlePORequestRef.current += 1;
            setSinglePOMode(true);
            setSinglePOId("");
          }}>
            {singlePOMode ? "Kembali ke transaksi gabungan" : "Pilih PO dulu"}
          </button>
        </div>
      )}

      {/* Modal Import dari Invoice */}
      {showImportModal && (
        <div onClick={() => setShowImportModal(false)} style={{
          position: "fixed", inset: 0, background: "rgba(15,23,42,0.55)",
          zIndex: 1000, display: "flex", alignItems: "center", justifyContent: "center",
          padding: 20, backdropFilter: "blur(4px)",
        }}>
          <div onClick={e => e.stopPropagation()} style={{
            background: "white", borderRadius: 16, width: "100%", maxWidth: 720,
            maxHeight: "88vh", overflow: "auto",
            boxShadow: "0 20px 60px rgba(0,0,0,0.18)",
          }}>
            <div style={{ padding: "20px 24px", borderBottom: "1px solid #e2e8f0", display: "flex", justifyContent: "space-between", alignItems: "center" }}>
              <div>
                <div style={{ fontSize: 17, fontWeight: 800 }}>📄 Import Item dari Invoice</div>
                <div style={{ fontSize: 12, color: "var(--color-muted)", marginTop: 2 }}>Pilih invoice (PO approved/invoiced) lalu centang item yang ingin diimport</div>
              </div>
              <button onClick={() => setShowImportModal(false)} style={{ background: "none", border: "none", fontSize: 20, cursor: "pointer", color: "#94a3b8" }}>✕</button>
            </div>

            <div style={{ padding: "16px 24px" }}>
              {invoiceLoading ? (
                <div style={{ textAlign: "center", padding: 40, color: "var(--color-muted)" }}>⏳ Memuat invoice...</div>
              ) : invoiceList.length === 0 ? (
                <div style={{ textAlign: "center", padding: 40, color: "var(--color-muted)" }}>
                  <div style={{ fontSize: 32, marginBottom: 8 }}>📭</div>
                  <div style={{ fontWeight: 600 }}>Tidak ada invoice tersedia</div>
                  <div style={{ fontSize: 12, marginTop: 4 }}>Pastikan PO sudah diapprove dan invoice sudah digenerate</div>
                </div>
              ) : (
                <div>
                  {/* Pilih Invoice */}
                  <div style={{ marginBottom: 14 }}>
                    <label style={{ fontSize: 11, fontWeight: 700, color: "var(--color-muted)", textTransform: "uppercase", letterSpacing: "0.05em", display: "block", marginBottom: 6 }}>Pilih Invoice</label>
                    <select
                      className="form-control"
                      value={selectedInvoice?.invoice_id || ""}
                      onChange={e => {
                        const inv = invoiceList.find(i => i.invoice_id === parseInt(e.target.value));
                        setSelectedInvoice(inv || null);
                        setSelectedItems({});
                      }}
                    >
                      <option value="">-- Pilih Invoice --</option>
                      {invoiceList.map(inv => (
                        <option key={inv.invoice_id} value={inv.invoice_id}>
                          {inv.nomor_invoice} | PO: {inv.nomor_po || "-"} | {inv.dapur} | {new Date(inv.tanggal_invoice).toLocaleDateString("id-ID")} | {inv.po_status?.toUpperCase()}
                        </option>
                      ))}
                    </select>
                  </div>

                  {/* Items dari Invoice yang dipilih */}
                  {selectedInvoice && (
                    <div>
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 8 }}>
                        <div style={{ fontSize: 12, fontWeight: 700, color: "var(--color-muted)", textTransform: "uppercase" }}>
                          📦 Item dalam {selectedInvoice.nomor_invoice} ({selectedInvoice.items.length} item)
                        </div>
                        <div style={{ display: "flex", gap: 8 }}>
                          <button className="btn btn-ghost btn-sm" style={{ fontSize: 11 }}
                            onClick={() => {
                              const all = {};
                              selectedInvoice.items.forEach(it => { all[it.invoice_detail_id] = true; });
                              setSelectedItems(all);
                            }}>✅ Pilih Semua</button>
                          <button className="btn btn-ghost btn-sm" style={{ fontSize: 11 }}
                            onClick={() => setSelectedItems({})}>✕ Batal Semua</button>
                        </div>
                      </div>

                      <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                        {selectedInvoice.items.map(it => (
                          <label key={it.invoice_detail_id} style={{
                            display: "flex", alignItems: "center", gap: 12,
                            padding: "10px 12px", borderRadius: 8, cursor: "pointer",
                            border: `1.5px solid ${selectedItems[it.invoice_detail_id] ? "#6366f1" : "#e2e8f0"}`,
                            background: selectedItems[it.invoice_detail_id] ? "rgba(99,102,241,0.05)" : "#fafafa",
                            transition: "all 0.12s",
                          }}>
                            <input
                              type="checkbox"
                              checked={!!selectedItems[it.invoice_detail_id]}
                              disabled={it.po_detail_id && !(it.qty_sisa > 0)}
                              onChange={e => toggleItemSelect(it.invoice_detail_id, e.target.checked)}
                              style={{ width: 16, height: 16, accentColor: "#6366f1", flexShrink: 0 }}
                            />
                            <div style={{ flex: 1 }}>
                              <div style={{ fontWeight: 700, fontSize: 13 }}>{it.nama_item}</div>
                              <div style={{ fontSize: 11, color: "var(--color-muted)", marginTop: 2 }}>
                                Qty di Invoice: <strong>{it.qty} {it.satuan}</strong>
                                {it.qty_sisa !== null && (
                                  <span style={{ marginLeft: 10, color: it.qty_sisa > 0 ? "#059669" : "#94a3b8" }}>
                                    · Sisa belum beli: <strong>{it.qty_sisa} {it.satuan}</strong>
                                  </span>
                                )}
                                {it.harga_beli > 0 && (
                                  <span style={{ marginLeft: 10 }}>· Harga: <strong>{formatRupiah(it.harga_beli)}</strong></span>
                                )}
                              </div>
                              {it.po_detail_id && (
                                <div style={{ fontSize: 10, color: "#6366f1", marginTop: 2, fontWeight: 600 }}>🔗 PO: {selectedInvoice.nomor_po} · {it.dapur}</div>
                              )}
                            </div>
                          </label>
                        ))}
                      </div>

                      <div style={{ marginTop: 16, display: "flex", gap: 10, justifyContent: "flex-end" }}>
                        <button className="btn btn-ghost" onClick={() => setShowImportModal(false)}>Batal</button>
                        <button
                          className="btn btn-primary"
                          onClick={handleImport}
                          disabled={Object.values(selectedItems).filter(Boolean).length === 0}
                        >
                          ✓ Import {Object.values(selectedItems).filter(Boolean).length} Item
                        </button>
                      </div>
                    </div>
                  )}
                </div>
              )}
            </div>
          </div>
        </div>
      )}

      <div style={{ display: "grid", gridTemplateColumns: "2fr 1fr", gap: 20, alignItems: "start" }}>
        <div>
          {/* Header Form */}
          <div className="card" style={{ marginBottom: 20 }}>
            <div className="card-title" style={{ marginBottom: 16 }}>📋 Informasi Transaksi</div>
            <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
              <div className="form-group">
                <label className="form-label">Tanggal Belanja *</label>
                <input type="date" className="form-control" value={form.tanggal_belanja}
                  onChange={e => setForm(p => ({ ...p, tanggal_belanja: e.target.value }))} />
              </div>
              <div className="form-group">
                <label className="form-label">Supplier</label>
                <select className="form-control" value={form.supplier_id}
                  onChange={e => setForm(p => ({ ...p, supplier_id: e.target.value }))}>
                  <option value="">-- Pilih Supplier / Input Manual --</option>
                  {supplierList.map(s => <option key={s.id} value={s.id}>{s.nama}</option>)}
                </select>
                {form.supplier_id && (() => {
                  const sup = supplierList.find(s => s.id === parseInt(form.supplier_id));
                  if (sup && sup.rekening) {
                    return (
                      <div style={{ fontSize: 12, color: "#4f46e5", fontWeight: 700, marginTop: 4 }}>
                        💳 Norek: {sup.nama_bank} · {sup.rekening}
                      </div>
                    );
                  }
                  return (
                    <div style={{ fontSize: 11, color: "var(--color-muted)", marginTop: 4 }}>
                      ⚠️ Supplier belum memiliki no rekening di master
                    </div>
                  );
                })()}
              </div>
              <div className="form-group" style={{ gridColumn: "1 / -1", borderTop: "1px dashed #e2e8f0", paddingTop: 16 }}>
                <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
                  <div>
                    <label className="form-label" style={{ color: "#4f46e5" }}>Jenis PO untuk alokasi</label>
                    <select className="form-control" value={form.jenis_po_alokasi}
                      onChange={e => setForm(p => ({ ...p, jenis_po_alokasi: e.target.value }))}>
                      <option value="">Semua jenis PO</option>
                      <option value="bahan_baku">Bahan baku</option>
                      <option value="ops">Operasional</option>
                    </select>
                  </div>
                  <div>
                    <label className="form-label" style={{ color: "#4f46e5" }}>Filter Alokasi PO (Dapur)</label>
                    <select className="form-control" value={form.dapur_id_alokasi}
                      onChange={e => setForm(p => ({ ...p, dapur_id_alokasi: e.target.value }))}>
                      <option value="">Semua Dapur (Default)</option>
                      {dapurList.map(d => <option key={d.id} value={d.id}>{d.nama} ({d.kode})</option>)}
                    </select>
                  </div>
                </div>
                <div style={{ fontSize: 11, color: "var(--color-muted)", marginTop: 4 }}>
                  PO hanya dicari sesuai jenis dan dapur yang dipilih. Supplier dapat ditentukan berbeda untuk tiap item.
                </div>
              </div>
              <div className="form-group" style={{ display: "flex", alignItems: "center", marginTop: 8 }}>
                <label style={{ display: "flex", alignItems: "center", gap: 8, cursor: "pointer", fontWeight: 700, fontSize: 13 }}>
                  <input type="checkbox" checked={transferContext ? false : form.is_lunas} disabled={Boolean(transferContext)} style={{ width: 18, height: 18 }}
                    onChange={e => setForm(p => ({ ...p, is_lunas: e.target.checked }))} />
                  <span>{transferContext ? "Pembayaran dicatat dari mutasi transfer" : "💵 Belanja Langsung Lunas (Cash/COD)"}</span>
                </label>
                {!form.is_lunas && !transferContext && (
                  <div style={{ fontSize: 11, color: "#f59e0b", marginLeft: 12, fontWeight: 600 }}>
                    ⚠️ Unchecked = Otomatis dicatat sebagai Hutang Supplier
                  </div>
                )}
              </div>
              {!form.supplier_id && (
                <>
                  <div className="form-group" style={{ gridColumn: "1 / -1" }}>
                    <label className="form-label">Nama Supplier (jika tidak ada di master)</label>
                    <input className="form-control" placeholder="Nama supplier / toko..."
                      value={form.supplier_nama} onChange={e => setForm(p => ({ ...p, supplier_nama: e.target.value }))} />
                  </div>
                  <div className="form-group">
                    <label className="form-label">Nama Bank Supplier (Manual)</label>
                    <input className="form-control" placeholder="mis: BCA, Mandiri..."
                      value={form.nama_bank_manual} onChange={e => setForm(p => ({ ...p, nama_bank_manual: e.target.value }))} />
                  </div>
                  <div className="form-group">
                    <label className="form-label">Nomor Rekening Supplier (Manual)</label>
                    <input className="form-control" placeholder="No. rekening..."
                      value={form.rekening_manual} onChange={e => setForm(p => ({ ...p, rekening_manual: e.target.value }))} />
                  </div>
                </>
              )}
              <div className="form-group" style={{ gridColumn: "1 / -1" }}>
                <label className="form-label">Catatan</label>
                <textarea className="form-control" rows={2} value={form.catatan}
                  onChange={e => setForm(p => ({ ...p, catatan: e.target.value }))} />
              </div>
            </div>
          </div>

          {singlePOMode && (
            <div className="card" style={{ marginBottom: 16, borderLeft: "4px solid var(--color-primary)" }}>
              <div className="card-title" style={{ marginBottom: 10 }}>Isi item otomatis dari satu PO draft</div>
              <select className="form-control" value={singlePOId}
                onChange={event => selectSinglePO(event.target.value)} disabled={loadingSinglePO}>
                <option value="">Pilih PO draft</option>
                {availablePos.filter(po => po.status === "draft").map(po => (
                  <option key={po.id} value={po.id}>{po.nomor_po} · {po.tanggal_po} · {po.dapur}</option>
                ))}
              </select>
              <div style={{ fontSize: 12, color: "var(--color-muted)", marginTop: 6 }}>
                Item, harga, supplier, qty tersisa, dan alokasi baris akan diisi otomatis. PO approved tetap dikonfirmasi melalui halaman PO.
              </div>
              {loadingSinglePO && <div style={{ fontSize: 12, marginTop: 8 }}>Memuat detail PO…</div>}
            </div>
          )}

          {/* Items */}
          <div style={{ marginBottom: 12, display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <div style={{ fontWeight: 700, fontSize: 15 }}>📦 Daftar Item ({items.length})</div>
            <div style={{ fontSize: 12, color: "var(--color-muted)" }}>
              🟢 Cocok dengan PO &nbsp; 🟡 Tidak ada PO &nbsp; ⬜ Belum dicari
            </div>
          </div>

          {items.map((item, idx) => (
            <ItemRow
              key={idx}
              idx={idx}
              item={item}
              onUpdate={updateItem}
              onRemove={removeItem}
              tanggal={form.tanggal_belanja}
              dapurId={form.dapur_id_alokasi}
              jenisPo={form.jenis_po_alokasi}
              supplierList={supplierList}
              defaultSupplierId={form.supplier_id}
              availablePos={availablePos}
            />
          ))}

          {!singlePOMode && (
            <button className="btn btn-ghost" style={{ width: "100%", marginTop: 4 }} onClick={addItem}>
              + Tambah Item
            </button>
          )}
        </div>

        {/* Sidebar summary */}
        <div style={{ position: "sticky", top: 20 }}>
          {/* Tombol Import dari Invoice */}
          <div style={{ background: "linear-gradient(135deg, #6366f1, #4f46e5)", borderRadius: 12, padding: "14px 16px", marginBottom: 12, color: "white" }}>
            <div style={{ fontWeight: 700, fontSize: 13, marginBottom: 4 }}>📄 Import dari Invoice</div>
            <div style={{ fontSize: 11, opacity: 0.85, marginBottom: 10, lineHeight: 1.5 }}>Jika PO sudah diapprove dan invoice sudah digenerate, Anda bisa import item langsung dari sana tanpa perlu input manual.</div>
            <button
              type="button"
              onClick={openImportModal}
              style={{
                width: "100%", padding: "8px", borderRadius: 8, border: "1.5px solid rgba(255,255,255,0.4)",
                background: "rgba(255,255,255,0.15)", color: "white", fontWeight: 700, fontSize: 13,
                cursor: "pointer", backdropFilter: "blur(4px)", transition: "background 0.15s",
              }}
              onMouseEnter={e => e.target.style.background = "rgba(255,255,255,0.25)"}
              onMouseLeave={e => e.target.style.background = "rgba(255,255,255,0.15)"}
            >
              📥 Pilih Invoice untuk Import
            </button>
          </div>

          <div className="card" style={{ marginBottom: 12 }}>
            <div className="card-title" style={{ marginBottom: 16 }}>💰 Ringkasan</div>
            <div style={{ marginBottom: 16 }}>
              {items.filter(it => it.nama_item).map((it, i) => {
                const sub = (parseFloat(it.qty_beli) || 0) * (parseFloat(it.harga_satuan) || 0);
                return (
                  <div key={i} style={{ display: "flex", justifyContent: "space-between", fontSize: 12, marginBottom: 6, padding: "4px 0", borderBottom: "1px solid #f1f5f9" }}>
                    <span style={{ color: "var(--color-muted)", maxWidth: 160, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                      {it.nama_item || "—"} ({it.qty_beli || 0} {it.satuan})
                    </span>
                    <span className="rupiah" style={{ fontWeight: 600 }}>{formatRupiah(sub)}</span>
                  </div>
                );
              })}
            </div>
            <div style={{ display: "flex", justifyContent: "space-between", fontWeight: 800, fontSize: 18, borderTop: "2px solid var(--color-border)", paddingTop: 12 }}>
              <span>Total</span>
              <span className="rupiah" style={{ color: "var(--color-primary)" }}>{formatRupiah(total)}</span>
            </div>
          </div>

          <div className="card" style={{ background: "rgba(99,102,241,0.04)", marginBottom: 12 }}>
            <div style={{ fontSize: 12, color: "var(--color-muted)", lineHeight: 1.7 }}>
              <div><strong>🔄 Cara kerja:</strong></div>
              <ul style={{ paddingLeft: 14, margin: "8px 0 0" }}>
                <li>Ketik nama item → sistem cari di PO approved</li>
                <li>Alokasi qty otomatis ke PO (FIFO berdasarkan tanggal PO)</li>
                <li>Jika item ada di 2 PO, qty dibagi otomatis</li>
                <li>Bisa edit alokasi manual jika perlu</li>
              </ul>
            </div>
          </div>

          <div style={{ display: "flex", gap: 12, marginBottom: 12 }}>
            <button className="btn btn-ghost" style={{ flex: 1, fontSize: 13, border: "1px solid var(--color-border)" }} onClick={handleSaveDraft}>
              💾 Simpan Draft (Lokal)
            </button>
            <button className="btn btn-ghost" style={{ fontSize: 13, color: "#ef4444", border: "1px solid #fee2e2" }} onClick={handleClearDraft} title="Hapus Draft">
              🗑️
            </button>
          </div>

          <button className="btn btn-primary" style={{ width: "100%", fontSize: 15, padding: "12px" }}
            disabled={saving || hasAllocationMismatch} onClick={handleSave}>
            {saving ? "⏳ Menyimpan..." : "✓ Selesai & Simpan Transaksi"}
          </button>
        </div>
      </div>

      <style>{`
        .hover-bg:hover { background: #f8fafc; }
      `}</style>
    </div>
  );
}

BelanjaCreate.title = "Catat Belanja";
