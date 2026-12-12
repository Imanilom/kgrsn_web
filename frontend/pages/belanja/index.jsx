import { useState, useEffect, useCallback, useMemo } from "react";
import Link from "next/link";
import { belanjaApi, belanjaHarianApi } from "@/lib/api";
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

function normalizeSupplierName(name) {
  return (name || "")
    .normalize("NFKD")
    .toLowerCase()
    .replace(/[\u0300-\u036f]/g, "")
    .replace(/[^a-z0-9]/g, "");
}

export default function BelanjaIndex() {
  const user = useCurrentUser();
  const [list, setList] = useState([]);
  const [loading, setLoading] = useState(true);
  const [filter, setFilter] = useState(() => ({
    dapur_id: "",
    supplier_id: "",
    status: "",
    search: "",
    ...currentMonthDateRange(),
  }));
  const [syncingPoHutang, setSyncingPoHutang] = useState(false);
  const [selected, setSelected] = useState([]); // for konsolidasi
  const [showKonsolidasi, setShowKonsolidasi] = useState(false);
  const defaultJatuhTempoStr = (() => { const d = new Date(); d.setDate(d.getDate() + 3); return d.toISOString().slice(0, 10); })();
  const [konsolidasiForm, setKonsolidasiForm] = useState({ jatuh_tempo: defaultJatuhTempoStr, catatan: "" });
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [success, setSuccess] = useState("");
  const [expanded, setExpanded] = useState({});
  const [summaryHarian, setSummaryHarian] = useState([]);
  const [loadingSummary, setLoadingSummary] = useState(false);

  const load = useCallback(() => {
    if (
      filter.tanggal_mulai
      && filter.tanggal_selesai
      && filter.tanggal_mulai > filter.tanggal_selesai
    ) {
      setList([]);
      setSummaryHarian([]);
      setError("Tanggal mulai tidak boleh melewati tanggal sampai.");
      setLoading(false);
      setLoadingSummary(false);
      return;
    }

    setError("");
    setLoading(true);
    const params = {
      tanggal_mulai: filter.tanggal_mulai || undefined,
      tanggal_selesai: filter.tanggal_selesai || undefined,
    };
    
    // Load belanja list
    belanjaApi.list(params)
      .then(r => setList(r.data))
      .catch(() => setError("Gagal memuat data"))
      .finally(() => setLoading(false));

    // Load summary harian
    setLoadingSummary(true);
    belanjaHarianApi.summary({
      dari: params.tanggal_mulai,
      sampai: params.tanggal_selesai,
    })
      .then(r => setSummaryHarian(r.data))
      .catch(() => {})
      .finally(() => setLoadingSummary(false));
  }, [filter.tanggal_mulai, filter.tanggal_selesai]);

  useEffect(() => {
    load();
  }, [load]);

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

  const supplierOptions = useMemo(() => {
    const options = new Map();
    list.forEach(transaction => {
      if (transaction.supplier_id != null) {
        options.set(transaction.supplier_id, {
          id: transaction.supplier_id,
          nama: transaction.supplier_nama || "Supplier tidak diketahui",
        });
      }
    });
    return Array.from(options.values()).sort((a, b) => a.nama.localeCompare(b.nama, "id"));
  }, [list]);

  const toggleSelect = (id) => setSelected(p => p.includes(id) ? p.filter(x => x !== id) : [...p, id]);

  const allDapurGroups = useMemo(() => {
    const groups = new Map();
    const getGroup = (id, name) => {
      const cleanName = (name || "").trim();
      const normalized = cleanName.toLowerCase();
      const key = id != null ? `dapur:${id}` : (normalized ? `name:${normalized}` : "dapur:unallocated");
      if (!groups.has(key)) {
        groups.set(key, { id: key, name: cleanName || "Dapur tidak diketahui", suppliers: new Map(), total: 0 });
      }
      return groups.get(key);
    };

    list.forEach(transaction => {
      if (transaction.is_estimasi && Number(transaction.total || 0) <= 0) {
        return;
      }
      const transactionGroups = new Map();
      const ensureTransactionGroup = (group, detail) => {
        if (!transactionGroups.has(group.id)) {
          transactionGroups.set(group.id, {
            transaction,
            details: new Map(),
            total: 0,
            isPrimaryGroup: transactionGroups.size === 0,
          });
        }
        const view = transactionGroups.get(group.id);
        if (detail && !view.details.has(detail.id)) {
          view.details.set(detail.id, {
            detail,
            qty: 0,
            subtotal: 0,
            allocations: [],
          });
        }
        return detail ? view.details.get(detail.id) : null;
      };

      const rawDetails = transaction.details || [];
      const hasPositiveDetails = rawDetails.some(
        d => (Number(d.qty_beli) || 0) > 0 || (Number(d.subtotal) || 0) > 0
      );

      rawDetails.forEach(detail => {
        const activeAllocations = (detail.alokasi || []).filter(
          allocation => allocation.status !== "superseded"
        );
        const detailQty = Number(detail.qty_beli) || 0;
        const detailSubtotal = Number(detail.subtotal) || 0;
        if (hasPositiveDetails && detailQty <= 0 && detailSubtotal <= 0 && activeAllocations.every(a => (Number(a.qty_alokasi) || 0) <= 0 && (Number(a.subtotal) || 0) <= 0)) {
          return;
        }

        let allocatedQty = 0;
        let allocatedSubtotal = 0;
        let hasUnitConversion = false;
        activeAllocations.forEach(allocation => {
          const qty = Number(allocation.qty_alokasi) || 0;
          const subtotal = allocation.subtotal != null
            ? Number(allocation.subtotal)
            : qty * (Number(allocation.harga_satuan) || Number(detail.harga_satuan) || 0);
          if (
            allocation.satuan_po
            && detail.satuan
            && allocation.satuan_po.trim().toLowerCase() !== detail.satuan.trim().toLowerCase()
          ) {
            hasUnitConversion = true;
          }
          const group = getGroup(
            allocation.dapur_id ?? transaction.auto_po_dapur_id,
            allocation.dapur || transaction.auto_po_dapur || "Belum dialokasikan"
          );
          const detailView = ensureTransactionGroup(group, detail);
          detailView.qty += qty;
          detailView.subtotal += subtotal;
          detailView.allocations.push(allocation);
          allocatedQty += qty;
          allocatedSubtotal += subtotal;
        });

        const unallocatedQty = Math.max(0, detailQty - allocatedQty);
        const unallocatedSubtotal = Math.max(0, detailSubtotal - allocatedSubtotal);
        const needsUnallocatedBucket = activeAllocations.length === 0
          ? (detailQty > 0 || detailSubtotal > 0 || !hasPositiveDetails)
          : (unallocatedSubtotal > 1 && (!hasUnitConversion || unallocatedSubtotal > 100));

        if (needsUnallocatedBucket) {
          const fallbackGroup = transaction.auto_po_dapur_id != null || transaction.auto_po_dapur
            ? getGroup(transaction.auto_po_dapur_id, transaction.auto_po_dapur)
            : getGroup("unallocated", "Belum dialokasikan");
          const detailView = ensureTransactionGroup(fallbackGroup, detail);
          detailView.qty += activeAllocations.length === 0 ? detailQty : unallocatedQty;
          detailView.subtotal += activeAllocations.length === 0 ? detailSubtotal : unallocatedSubtotal;
        }
      });

      if (transactionGroups.size === 0) {
        const fallbackGroup = transaction.auto_po_dapur_id != null || transaction.auto_po_dapur
          ? getGroup(transaction.auto_po_dapur_id, transaction.auto_po_dapur)
          : getGroup("unallocated", "Belum dialokasikan");
        transactionGroups.set(fallbackGroup.id, {
          transaction,
          details: new Map(),
          total: Number(transaction.total) || 0,
          isPrimaryGroup: true,
        });
      }

      transactionGroups.forEach((view, groupId) => {
        view.details = Array.from(view.details.values());
        view.total = view.details.length
          ? view.details.reduce((sum, detail) => sum + detail.subtotal, view.total)
          : view.total;
        const group = groups.get(groupId);
        const supplierName = transaction.supplier_nama || "Supplier tidak diketahui";
        const supplierKey = transaction.supplier_id == null
          ? `name:${supplierName}`
          : `supplier:${transaction.supplier_id}`;
        if (!group.suppliers.has(supplierKey)) {
          group.suppliers.set(supplierKey, {
            id: supplierKey,
            name: supplierName,
            transactions: [],
            total: 0,
          });
        }
        const supplierGroup = group.suppliers.get(supplierKey);
        supplierGroup.transactions.push(view);
        supplierGroup.total += view.total;
        group.total += view.total;
      });
    });

    return Array.from(groups.values())
      .map(group => ({
        ...group,
        suppliers: Array.from(group.suppliers.values()).sort((a, b) =>
          a.name.localeCompare(b.name, "id")
        ),
      }))
      .sort((a, b) => {
        if (a.id === "dapur:unallocated") return 1;
        if (b.id === "dapur:unallocated") return -1;
        return a.name.localeCompare(b.name, "id");
      });
  }, [list]);

  const dapurOptions = allDapurGroups.map(group => ({ id: group.id, nama: group.name }));
  const searchQuery = filter.search.trim().toLowerCase();
  const dapurGroups = useMemo(() => {
    const groups = allDapurGroups
      .filter(group => !filter.dapur_id || group.id === filter.dapur_id)
      .map(group => {
        const suppliers = group.suppliers
          .map(supplier => {
            const transactions = supplier.transactions.filter(({ transaction }) => {
              if (filter.supplier_id && String(transaction.supplier_id) !== filter.supplier_id) return false;
              if (filter.status && transaction.status !== filter.status) return false;
              if (!searchQuery) return true;
              const haystack = [
                transaction.nomor_transaksi,
                transaction.supplier_nama,
                transaction.nomor_nota_supplier,
                ...(transaction.receipt_numbers || []),
                transaction.auto_po_nomor,
                transaction.auto_po_dapur,
                transaction.hutang_nomor,
                group.name,
                ...(transaction.details || []).flatMap(d => [
                  d.nama_item,
                  ...(d.alokasi || []).flatMap(a => [a.nomor_po, a.dapur]),
                ]),
              ].filter(Boolean).join(" ").toLowerCase();
              return haystack.includes(searchQuery);
            });
            return {
              ...supplier,
              transactions,
              total: transactions.reduce((sum, transaction) => sum + transaction.total, 0),
            };
          })
          .filter(supplier => supplier.transactions.length > 0);
        return {
          ...group,
          suppliers,
          total: suppliers.reduce((sum, supplier) => sum + supplier.total, 0),
        };
      })
      .filter(group => group.suppliers.length > 0);

    const primaryGroupByTransaction = new Map();
    groups.forEach(group => {
      group.suppliers.forEach(supplier => {
        supplier.transactions.forEach(({ transaction }) => {
          if (!primaryGroupByTransaction.has(transaction.id)) {
            primaryGroupByTransaction.set(transaction.id, group.id);
          }
        });
      });
    });

    return groups.map(group => ({
      ...group,
      suppliers: group.suppliers.map(supplier => ({
        ...supplier,
        transactions: supplier.transactions.map(view => ({
          ...view,
          isPrimaryGroup: primaryGroupByTransaction.get(view.transaction.id) === group.id,
        })),
      })),
    }));
  }, [allDapurGroups, filter.dapur_id, filter.supplier_id, filter.status, searchQuery]);

  const supplierDateGroups = useMemo(() => {
    const groups = new Map();
    dapurGroups.forEach(dapurGroup => {
      dapurGroup.suppliers.forEach(supplier => {
        supplier.transactions.forEach(transactionView => {
          const date = transactionView.transaction.tanggal_belanja;
          const supplierKey = normalizeSupplierName(supplier.name) || supplier.id;
          const key = `${supplierKey}:${date}`;
          if (!groups.has(key)) {
            groups.set(key, {
              id: key,
              supplierName: supplier.name,
              date,
              transactions: new Map(),
              total: 0,
            });
          }
          const dateGroup = groups.get(key);
          let transaction = dateGroup.transactions.get(transactionView.transaction.id);
          if (!transaction) {
            transaction = {
              ...transactionView,
              details: new Map(),
              dapurNames: new Set(),
            };
            dateGroup.transactions.set(transactionView.transaction.id, transaction);
          } else {
            transaction.total += transactionView.total;
            transaction.isPrimaryGroup = transaction.isPrimaryGroup || transactionView.isPrimaryGroup;
          }
          transaction.dapurNames.add(dapurGroup.name);
          transactionView.details.forEach(detailView => {
            const existingDetail = transaction.details.get(detailView.detail.id);
            if (existingDetail) {
              existingDetail.qty += detailView.qty;
              existingDetail.subtotal += detailView.subtotal;
              existingDetail.allocations.push(...detailView.allocations);
            } else {
              transaction.details.set(detailView.detail.id, { ...detailView, allocations: [...detailView.allocations] });
            }
          });
        });
      });
    });

    return Array.from(groups.values())
      .map(group => {
        const transactions = Array.from(group.transactions.values())
          .map(transaction => {
            const seenDapur = new Set();
            const dedupedDapurs = Array.from(transaction.dapurNames).filter(name => {
              const norm = (name || "").trim().toLowerCase();
              if (!norm || seenDapur.has(norm)) return false;
              seenDapur.add(norm);
              return true;
            });
            const poMap = new Map();
            const txObj = transaction.transaction;
            if (txObj.auto_po_id && txObj.auto_po_nomor) {
              poMap.set(txObj.auto_po_id, {
                po_id: txObj.auto_po_id,
                nomor_po: txObj.auto_po_nomor,
                tanggal_po: txObj.auto_po_tanggal,
              });
            }
            const mergedDetails = Array.from(transaction.details.values());
            mergedDetails.forEach(detailView => {
              (detailView.allocations || []).forEach(a => {
                if (a.po_id && a.nomor_po && !poMap.has(a.po_id)) {
                  poMap.set(a.po_id, {
                    po_id: a.po_id,
                    nomor_po: a.nomor_po,
                    tanggal_po: a.tanggal_po,
                  });
                }
              });
            });
            return {
              ...transaction,
              details: mergedDetails,
              dapurNames: dedupedDapurs,
              poRefs: Array.from(poMap.values()),
            };
          })
          .sort((a, b) => b.transaction.id - a.transaction.id);
        return {
          ...group,
          transactions,
          total: transactions.reduce((sum, transaction) => sum + transaction.total, 0),
          totalActual: transactions.reduce(
            (sum, transaction) => sum + (!transaction.transaction.is_estimasi ? transaction.total : 0),
            0,
          ),
          totalEstimate: transactions.reduce(
            (sum, transaction) => sum + (transaction.transaction.is_estimasi ? transaction.total : 0),
            0,
          ),
        };
      })
      .sort((a, b) => (
        b.date.localeCompare(a.date) || a.supplierName.localeCompare(b.supplierName, "id")
      ));
  }, [dapurGroups]);

  const visibleList = useMemo(() => {
    const transactionIds = new Set();
    dapurGroups.forEach(group => {
      group.suppliers.forEach(supplier => {
        supplier.transactions.forEach(({ transaction }) => transactionIds.add(transaction.id));
      });
    });
    return list.filter(transaction => transactionIds.has(transaction.id));
  }, [list, dapurGroups]);
  const visibleActualList = visibleList.filter(transaction => !transaction.is_estimasi);
  const visibleEstimateList = visibleList.filter(transaction => transaction.is_estimasi);
  const unpaidList = visibleActualList.filter(transaction => transaction.status !== "lunas");
  const allUnpaidSelected = unpaidList.length > 0 && unpaidList.every(transaction => selected.includes(transaction.id));
  const toggleSelectAll = () => {
    setSelected(allUnpaidSelected ? [] : unpaidList.map(transaction => transaction.id));
  };
  const totalVisibleValue = filter.dapur_id
    ? dapurGroups.reduce((sum, group) => sum + group.suppliers.reduce(
      (supplierTotal, supplier) => supplierTotal + supplier.transactions.reduce(
        (transactionTotal, { transaction, total }) =>
          transactionTotal + (!transaction.is_estimasi ? total : 0),
        0,
      ),
      0,
    ), 0)
    : visibleActualList.reduce((sum, transaction) => sum + transaction.total, 0);

  const visibleSummaryHarian = useMemo(() => {
    if (!filter.dapur_id) return summaryHarian;
    const selectedGroup = allDapurGroups.find(group => group.id === filter.dapur_id);
    if (!selectedGroup) return [];
    const perDay = new Map();
    selectedGroup.suppliers.forEach(supplier => {
      supplier.transactions.forEach(({ transaction, total }) => {
        if (transaction.is_estimasi) return;
        const date = transaction.tanggal_belanja;
        if (!perDay.has(date)) {
          perDay.set(date, {
            tanggal: date,
            total: 0,
            jumlah_transaksi: 0,
            supplier_list: [],
            transaction_ids: new Set(),
          });
        }
        const day = perDay.get(date);
        day.total += total;
        if (!day.transaction_ids.has(transaction.id)) {
          day.transaction_ids.add(transaction.id);
          day.jumlah_transaksi += 1;
        }
        if (!day.supplier_list.includes(supplier.name)) day.supplier_list.push(supplier.name);
      });
    });
    return Array.from(perDay.values())
      .map(({ transaction_ids, ...day }) => day)
      .sort((a, b) => b.tanggal.localeCompare(a.tanggal));
  }, [allDapurGroups, filter.dapur_id, summaryHarian]);

  const totalSelected = selected.reduce((s, id) => s + (list.find(t => t.id === id)?.total || 0), 0);
  const isAuditor = user?.role === "auditor";
  const canPayOrConsolidate = !["auditor", "admin_koperasi"].includes(user?.role);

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

      {/* Summary Harian SPPG */}
      <div style={{ marginBottom: 20 }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 10 }}>
          <div style={{ fontWeight: 800, fontSize: 14, color: "var(--color-text)", textTransform: "uppercase", letterSpacing: "0.05em" }}>
            🚛 Total Belanja Harian (Kirim ke SPPG)
          </div>
          <span style={{ fontSize: 11, color: "var(--color-muted)" }}>*Meskipun belum dibayar, belanja tetap tercatat dikirim</span>
        </div>
        {loadingSummary ? (
          <div style={{ color: "var(--color-muted)", fontSize: 13 }}>Loading summary harian...</div>
        ) : visibleSummaryHarian.length === 0 ? (
          <div style={{ background: "white", padding: 16, borderRadius: 10, border: "1px solid var(--color-border)", color: "var(--color-muted)", fontSize: 13 }}>
            Belum ada transaksi belanja dalam periode ini.
          </div>
        ) : (
          <div style={{ display: "flex", gap: 12, overflowX: "auto", paddingBottom: 8 }}>
            {visibleSummaryHarian.map(item => (
              <div key={item.tanggal} style={{
                background: "white", minWidth: 200, padding: "12px 16px", borderRadius: 10,
                border: "1px solid var(--color-border)", borderTop: "3px solid var(--color-primary)", flexShrink: 0
              }}>
                <div style={{ fontSize: 11, fontWeight: 700, color: "var(--color-muted)" }}>{formatDate(item.tanggal)}</div>
                <div style={{ fontSize: 16, fontWeight: 800, color: "var(--color-primary)", margin: "4px 0" }}>{formatRupiah(item.total)}</div>
                <div style={{ fontSize: 11, color: "var(--color-muted)" }}>
                  {item.jumlah_transaksi} trans · {item.supplier_list.slice(0, 2).join(", ")}{item.supplier_list.length > 2 ? "..." : ""}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* Filter */}
      <div className="card" style={{ marginBottom: 16, padding: "14px 16px" }}>
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(180px, 1fr))", gap: 10, alignItems: "end" }}>
          <div>
            <label className="form-label">Tanggal Mulai</label>
            <input
              type="date"
              className="form-control"
              value={filter.tanggal_mulai}
              onChange={event => {
                setSelected([]);
                setFilter(current => ({
                  ...current,
                  tanggal_mulai: event.target.value,
                }));
              }}
            />
          </div>
          <div>
            <label className="form-label">Tanggal Sampai</label>
            <input
              type="date"
              className="form-control"
              value={filter.tanggal_selesai}
              onChange={event => {
                setSelected([]);
                setFilter(current => ({
                  ...current,
                  tanggal_selesai: event.target.value,
                }));
              }}
            />
          </div>
          <div>
            <label className="form-label">Dapur / SPPG</label>
            <select className="form-control" value={filter.dapur_id} onChange={event => {
              setSelected([]);
              setFilter(current => ({ ...current, dapur_id: event.target.value }));
            }}>
              <option value="">Semua Dapur</option>
              {dapurOptions.map(dapur => (
                <option key={dapur.id} value={dapur.id}>{dapur.nama}</option>
              ))}
            </select>
          </div>
          <div>
            <label className="form-label">Supplier</label>
            <select className="form-control" value={filter.supplier_id} onChange={e => {
              setSelected([]);
              setFilter(p => ({ ...p, supplier_id: e.target.value }));
            }}>
              <option value="">Semua Supplier</option>
              {supplierOptions.map(s => <option key={s.id} value={s.id}>{s.nama}</option>)}
            </select>
          </div>
          <div>
            <label className="form-label">Status</label>
            <select className="form-control" value={filter.status} onChange={e => {
              setSelected([]);
              setFilter(p => ({ ...p, status: e.target.value }));
            }}>
              <option value="">Semua</option>
              <option value="draft">Draft</option>
              <option value="lunas">Lunas</option>
              <option value="sebagian">Sebagian</option>
            </select>
          </div>
          <div>
            <label className="form-label">Cari Transaksi / Nota / PO</label>
            <input
              type="text"
              className="form-control"
              placeholder="No transaksi, no nota, PO, dapur, item..."
              value={filter.search}
              onChange={event => {
                setSelected([]);
                setFilter(current => ({ ...current, search: event.target.value }));
              }}
            />
          </div>
          <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              onClick={() => {
                setSelected([]);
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
              setFilter({
                dapur_id: "",
                supplier_id: "",
                status: "",
                search: "",
                ...currentMonthDateRange(),
              });
            }}>Reset</button>
          </div>
        </div>
      </div>

      {/* Summary */}
      {visibleList.length > 0 && (
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(160px, 1fr))", gap: 10, marginBottom: 16 }}>
          {[
            { label: "Transaksi Aktual", value: visibleActualList.length, color: "var(--color-primary)", icon: "🛒" },
            { label: "Nilai Belanja Aktual", value: formatRupiah(totalVisibleValue), color: "#374151", icon: "💰" },
            { label: "Draft / Belum Lunas (Aktual)", value: visibleActualList.filter(t => t.status === "draft").length, color: "#f59e0b", icon: "📝" },
            { label: "Estimasi PO · Belum Dibeli", value: visibleEstimateList.length, color: "#b45309", icon: "📋" },
          ].map(c => (
            <div key={c.label} className="card" style={{ padding: "12px 16px" }}>
              <div style={{ fontSize: 11, color: "var(--color-muted)", fontWeight: 600 }}>{c.icon} {c.label}</div>
              <div style={{ fontSize: 20, fontWeight: 800, color: c.color, marginTop: 4 }}>{c.value}</div>
              {c.label.startsWith("Estimasi PO") && (
                <div style={{ fontSize: 11, color: "var(--color-muted)", marginTop: 2 }}>Menunggu nota aktual di halaman PO</div>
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
              Pilih semua transaksi belum lunas ({unpaidList.length})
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
                        onClick={() => setExpanded(current => ({ ...current, [rowKey]: !current[rowKey] }))}
                      >
                        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                          <span style={{ fontWeight: 800, color: "var(--color-primary)", fontSize: 14 }}>{t.nomor_transaksi}</span>
                          <span style={{ padding: "2px 8px", borderRadius: 99, fontSize: 11, fontWeight: 700, background: sc.bg, color: sc.text }}>{sc.label}</span>
                          {t.is_estimasi && (
                            <span style={{ padding: "2px 8px", borderRadius: 99, fontSize: 11, fontWeight: 700, background: "#fff7ed", color: "#b45309" }}>
                              ESTIMASI · BELUM DIBELI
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
                          🏠 {dapurNames.join(", ")} · {details.length} item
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
                        <table style={{ width: "100%", fontSize: 12, borderCollapse: "collapse" }}>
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
                            {details.map(({ detail: d, qty, subtotal, allocations }) => (
                              <tr key={d.id} style={{ borderTop: "1px solid #e2e8f0" }}>
                                <td style={{ padding: "6px 8px", fontWeight: 600 }}>{d.nama_item}</td>
                                <td style={{ padding: "6px 8px", textAlign: "right" }}>{qty} {d.satuan}</td>
                                <td style={{ padding: "6px 8px", textAlign: "right" }} className="rupiah">{formatRupiah(d.harga_satuan)}</td>
                                <td style={{ padding: "6px 8px", textAlign: "right" }} className="rupiah">{formatRupiah(subtotal)}</td>
                                <td style={{ padding: "6px 8px" }}>
                                  {allocations.map(a => (
                                    <Link key={a.id} href={`/po/${a.po_id}#supplier-receipts`} className="alokasi-badge" style={{ marginRight: 4, marginBottom: 2, display: "inline-flex", textDecoration: "none" }}>
                                      {a.nomor_po}: {a.qty_alokasi} {d.satuan}
                                    </Link>
                                  ))}
                                  {!allocations.length && <span style={{ color: "#94a3b8", fontSize: 11 }}>Belum dialokasikan ke PO</span>}
                                </td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    )}
                  </div>
                );
              })}
            </section>
          ))}
        </>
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
