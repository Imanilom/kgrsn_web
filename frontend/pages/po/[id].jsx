import { Fragment, useEffect, useState, useCallback, useMemo, memo } from "react";
import { useRouter } from "next/router";
import { poApi, invoiceApi, sjApi, hargaApi, jadwalPMApi, configApi, supplierApi, belanjaApi, getApiErrorMessage } from "@/lib/api";
import { formatRupiah, formatDate, StatusBadge } from "@/components/Layout";
import Link from "next/link";
import SupplierPicker from "@/components/SupplierPicker";

export default function PODetail() {
  const router = useRouter();
  const { id } = router.query;
  const [po, setPo] = useState(null);
  const [loading, setLoading] = useState(true);
  const [catalog, setCatalog] = useState([]);
  const [user, setUser] = useState(null);
  const [paguInfo, setPaguInfo] = useState(null);
  const [budgetBreakdown, setBudgetBreakdown] = useState(null);
  const [budgetRechecks, setBudgetRechecks] = useState([]);
  const [margin, setMargin] = useState(15); // default 15%
  const [belanjaStatus, setBelanjaStatus] = useState({}); // { po_detail_id: { qty_terbeli, qty_sisa, persen_terbeli } }
  const [purchaseHealth, setPurchaseHealth] = useState(null);
  const [supplierReceiptStatus, setSupplierReceiptStatus] = useState(null);
  const [supplierList, setSupplierList] = useState([]);
  const [editingTransaction, setEditingTransaction] = useState(null);
  const [savingTransaction, setSavingTransaction] = useState(false);
  const [syncingSupplierReceipts, setSyncingSupplierReceipts] = useState(false);
  const [draftPurchaseOrders, setDraftPurchaseOrders] = useState([]);
  const [selectedSupplierByDetail, setSelectedSupplierByDetail] = useState({});
  const [changingSupplierDetailId, setChangingSupplierDetailId] = useState(null);
  const [receiptSupplierId, setReceiptSupplierId] = useState(null);
  const [savingReceiptMappings, setSavingReceiptMappings] = useState(false);
  const [receiptForm, setReceiptForm] = useState({ tanggal_nota: new Date().toISOString().slice(0, 10), nomor_nota: "", details: [] });
  const [priceImpacts, setPriceImpacts] = useState([]);
  const [selectedImpactPOs, setSelectedImpactPOs] = useState([]);
  const [applyingPriceImpacts, setApplyingPriceImpacts] = useState(false);
  const [showInvoiceModal, setShowInvoiceModal] = useState(false);
  const [showSJModal, setShowSJModal] = useState(false);
  const [showAddItemModal, setShowAddItemModal] = useState(false);
  const defaultJatuhTempoStr = (() => { const d = new Date(); d.setDate(d.getDate() + 1); return d.toISOString().slice(0, 10); })();
  const [invoiceForm, setInvoiceForm] = useState({ tanggal_invoice: "", jatuh_tempo: defaultJatuhTempoStr, catatan: "" });
  const [sjForm, setSJForm] = useState({ tanggal_kirim: new Date().toISOString().slice(0, 10), pengirim: "", penerima: "", catatan: "" });
  const [actionLoading, setActionLoading] = useState(false);
  const [error, setError] = useState("");
  const [success, setSuccess] = useState("");
  const [syncing, setSyncing] = useState(false);

  // Edit state per item
  const [editingId, setEditingId] = useState(null);
  const [editNamaItem, setEditNamaItem] = useState("");
  const [editQty, setEditQty] = useState("");
  const [editHarga, setEditHarga] = useState("");
  const [editHargaJual, setEditHargaJual] = useState(""); // digunakan admin saja
  const [editHargaJualFixed, setEditHargaJualFixed] = useState(0); // nilai read-only untuk non-admin
  const [editSatuan, setEditSatuan] = useState("");
  const [reorderingItems, setReorderingItems] = useState(false);

  // Add item state
  const [addMode, setAddMode] = useState("catalog"); // "catalog" | "manual"
  const [addSearch, setAddSearch] = useState("");
  const [addManual, setAddManual] = useState({ nama_item: "", satuan: "pcs", qty: "", harga_satuan: "", harga_jual: "", supplier_id: null, supplier_name: "" });
  const [addCatalogItem, setAddCatalogItem] = useState(null);
  const [addSupplierId, setAddSupplierId] = useState(null);
  const [addSupplierName, setAddSupplierName] = useState("");
  const [addQty, setAddQty] = useState("");
  const [addSaving, setAddSaving] = useState(false);

  useEffect(() => {
    const userData = localStorage.getItem("user");
    if (userData) setUser(JSON.parse(userData));
  }, []);
  const isAdmin = ["super_admin", "admin"].includes(user?.role);
  const isAuditor = user?.role === "auditor";
  const isAkuntan = user?.role === "akuntan";
  const canDeletePO = ["super_admin", "admin", "admin_koperasi"].includes(user?.role);
  const canApprove = ["super_admin", "admin"].includes(user?.role);
  const canViewPurchaseHealth = ["super_admin", "admin", "admin_koperasi", "auditor", "finance", "akuntan"].includes(user?.role);
  const canManageSupplierReceipts = ["super_admin", "admin", "admin_koperasi", "finance", "akuntan"].includes(user?.role);
  const getDisplayPrice = (h) => isAkuntan ? (Number(h.harga_jual) || Number(h.harga_beli) || 0) : (Number(h.harga_beli) || 0);

  const load = useCallback(() => {
    if (!id) return;
    setLoading(true);
    poApi.get(id)
      .then(r => {
        setPo(r.data);
        setInvoiceForm(prev => ({ ...prev, tanggal_invoice: r.data.tanggal_po }));
        setLoading(false);
        
        // load pagu
        if (r.data?.dapur_id && r.data?.tanggal_po) {
          jadwalPMApi.paguCheck(r.data.dapur_id, r.data.tanggal_po)
            .then(p => setPaguInfo(p.data))
            .catch(() => setPaguInfo(null));
        } else {
          setPaguInfo(null);
        }
        
        // Load belanja status (only for admin)
        if (isAdmin) {
          poApi.belanjaStatus(id)
            .then(bs => {
              const map = {};
              bs.data.forEach(b => { map[b.po_detail_id] = b; });
              setBelanjaStatus(map);
            })
            .catch(() => {});
        }
        if (canViewPurchaseHealth) {
          poApi.supplierReceipts(id)
            .then(r => setSupplierReceiptStatus(r.data))
            .catch(err => {
              setSupplierReceiptStatus(null);
              setError(err.response?.data?.detail || "Gagal memuat status nota supplier");
            });
        }
        if (canViewPurchaseHealth) {
          poApi.belanjaHealth(id)
            .then(health => setPurchaseHealth(health.data))
            .catch(err => {
              setPurchaseHealth(null);
              setError(err.response?.data?.detail || "Gagal memuat pemeriksaan kesehatan PO");
            });
        }
      })
      .catch(() => { setError("PO tidak ditemukan"); setLoading(false); });
  }, [id, canViewPurchaseHealth, canManageSupplierReceipts, isAdmin]);

  useEffect(() => { load(); }, [load]);

  // Load catalog and margin
  useEffect(() => {
    hargaApi.current().then(r => setCatalog(r.data)).catch(() => {});
    configApi.getMargin().then(m => setMargin(m)).catch(() => {});
  }, []);

  useEffect(() => {
    if (!canManageSupplierReceipts) return;
    supplierApi.list({ is_active: true })
      .then(r => setSupplierList(r.data))
      .catch(err => setError(err.response?.data?.detail || "Gagal memuat daftar supplier"));
  }, [canManageSupplierReceipts]);

  useEffect(() => {
    if (
      !router.isReady
      || !router.asPath.includes("#supplier-receipts")
      || !supplierReceiptStatus
    ) return undefined;
    const frame = requestAnimationFrame(() => {
      document.getElementById("supplier-receipts")?.scrollIntoView({
        behavior: "smooth",
        block: "start",
      });
    });
    return () => cancelAnimationFrame(frame);
  }, [router.asPath, router.isReady, supplierReceiptStatus]);

  useEffect(() => {
    if (receiptSupplierId == null) return undefined;
    const frame = requestAnimationFrame(() => {
      document.getElementById("supplier-receipt-form")?.scrollIntoView({
        behavior: "smooth",
        block: "center",
      });
    });
    return () => cancelAnimationFrame(frame);
  }, [receiptSupplierId]);

  const showSuccess = (msg) => {
    setSuccess(msg);
    setTimeout(() => setSuccess(""), 3000);
  };

  const handleApprove = async () => {
    if (!confirm("Approve PO ini?")) return;
    try { await poApi.approve(id); load(); }
    catch (err) { setError(err.response?.data?.detail || "Gagal approve"); }
  };

  const handleSupplierCreated = useCallback((created) => {
    if (!created?.id) return;
    setSupplierList(current => {
      if (current.some(item => String(item.id) === String(created.id))) return current;
      return [...current, created].sort((a, b) => (a.nama || "").localeCompare(b.nama || "", "id"));
    });
  }, []);

  const saveSupplierMapping = async (item) => {
    const supplierId = Number(selectedSupplierByDetail[item.po_detail_id]);
    if (!supplierId) {
      setError("Pilih supplier untuk item ini terlebih dahulu");
      return;
    }
    try {
      setError("");
      const result = await poApi.saveSupplierMapping(id, {
        po_detail_id: item.po_detail_id,
        supplier_id: supplierId,
        remaining_only: Boolean(item.remaining_only),
      });
      setSupplierReceiptStatus(result.data);
      setChangingSupplierDetailId(null);
      try {
        const health = await poApi.belanjaHealth(id);
        setPurchaseHealth(health.data);
      } catch { /* ignore secondary refresh failure */ }
      const mappedSupplier = result.data.suppliers?.find(
        supplier => Number(supplier.supplier_id) === supplierId && supplier.has_remaining_qty
      );
      if (mappedSupplier) openSupplierReceipt(mappedSupplier);
      showSuccess(
        item.remaining_only
          ? `Supplier untuk sisa ${item.nama_item} disimpan. Lengkapi qty dan harga aktual pada nota.`
          : `Supplier ${item.nama_item} disimpan. Lengkapi qty dan harga aktual pada nota.`
      );
    } catch (err) {
      setError(getApiErrorMessage(err, "Gagal menyimpan pemetaan supplier per dapur"));
    }
  };

  const handleSyncSupplierReceipts = async () => {
    setSyncingSupplierReceipts(true);
    setError("");
    try {
      const result = await poApi.syncSupplierReceiptEstimates(id);
      setSupplierReceiptStatus(result.data);
      const health = await poApi.belanjaHealth(id);
      setPurchaseHealth(health.data);
      if (result.data.unresolved?.length) {
        setError("Sebagian item belum siap dicatat. Lengkapi pemetaan supplier atau harga pada panel yang ditampilkan.");
      } else {
        showSuccess("Pencatatan nota untuk sisa PO sudah disiapkan. Pilih Catat nota pada item terkait.");
      }
    } catch (err) {
      setError(err.response?.data?.detail || "Gagal menyiapkan pencatatan nota untuk PO ini.");
    } finally {
      setSyncingSupplierReceipts(false);
    }
  };

  const openSupplierReceipt = (supplier) => {
    if (!supplier.has_remaining_qty) {
      setError("Tidak ada sisa qty yang perlu dicatat untuk supplier ini. Periksa status pembelian dan stok gudang di ringkasan PO.");
      return;
    }
    setReceiptSupplierId(supplier.supplier_id);
    poApi.list({ dapur_id: po.dapur_id, status: "draft", size: 100 })
      .then(result => setDraftPurchaseOrders(result.data.data || []))
      .catch(err => setError(err.response?.data?.detail || "Gagal memuat PO draft tujuan"));
    setReceiptForm({
      tanggal_nota: po.tanggal_po || new Date().toISOString().slice(0, 10),
      nomor_nota: "",
      details: supplier.details.map(detail => ({
        ...detail,
        satuan_po: detail.satuan,
        supplier_id: String(supplier.supplier_id),
        supplier_nama: supplier.supplier_nama,
        late_receipt: supplier.receipt_status === "confirmed",
        qty_diterima: "",
        satuan: detail.satuan_po || detail.satuan,
        qty_diterima_sebelumnya: detail.qty_diterima,
        harga_satuan: "",
      })),
    });
  };

  const saveReceiptSupplierMappings = async () => {
    const mappings = receiptForm.details
      .filter(detail => (
        detail.po_detail_id
        && Number(detail.supplier_id) !== Number(receiptSupplierId)
      ))
      .map(detail => ({
        po_detail_id: detail.po_detail_id,
        supplier_id: Number(detail.supplier_id),
      }));
    if (!mappings.length) return;
      const hasRecordedReceipt = mappings.some(mapping => (
        receiptDetailByPoDetail.get(Number(mapping.po_detail_id))?.has_positive_receipt_record
      ));
      if (
        hasRecordedReceipt
        && !window.confirm(
          "Item ini sudah tercatat pada nota. Koreksi ini akan memindahkan baris nota dan nilai pembayaran item ke supplier baru; item lain tetap pada supplier lama. Lanjutkan?"
        )
      ) return;

    setSavingReceiptMappings(true);
    setError("");
    try {
        const result = await poApi.reassignSupplierMappings(id, {
          mappings,
          confirmed_recorded_transfer: hasRecordedReceipt,
        });
      setSupplierReceiptStatus(result.data);
      setReceiptSupplierId(null);
      showSuccess(
          hasRecordedReceipt
            ? `Pemetaan ${mappings.length} item diperbarui; baris nota dan porsi pembayaran item tercatat dipindahkan ke supplier baru.`
            : `Pemetaan ${mappings.length} item diperbarui untuk PO ini dan disimpan sebagai default supplier per dapur/item. Buka supplier yang sesuai untuk mencatat notanya.`
      );
      try {
        const health = await poApi.belanjaHealth(id);
        setPurchaseHealth(health.data);
      } catch (err) {
        setError(err.response?.data?.detail || "Pemetaan tersimpan, tetapi ringkasan pembelian gagal diperbarui.");
      }
    } catch (err) {
      setError(err.response?.data?.detail || "Gagal memperbarui pemetaan supplier.");
    } finally {
      setSavingReceiptMappings(false);
    }
  };

  const updateReceiptDetail = (index, patch) => {
    setReceiptForm(current => ({
      ...current,
      details: current.details.map((detail, detailIndex) =>
        detailIndex === index ? { ...detail, ...patch } : detail
      ),
    }));
  };

  const fillReceiptAsPlanned = () => {
    setReceiptForm(current => ({
      ...current,
      details: current.details.map(detail => ({
        ...detail,
        qty_diterima: isLockedFinalReceiptDetail(detail)
          ? ""
          : String(detail.qty_sisa ?? detail.qty_rencana ?? 0),
        satuan: detail.satuan_po || detail.satuan,
        harga_satuan: String(detail.harga_rencana ?? detail.harga_satuan ?? 0),
        shortage_action: "",
        target_po_id: "",
      })),
    }));
  };

  const getReceiptShortage = (detail) => isLockedFinalReceiptDetail(detail)
    ? 0
    : Math.max(
      Number(detail.qty_sisa || 0) - (Number(detail.qty_diterima) || 0),
      0,
    );

  const getReceiptPriceDifference = (detail) => {
    if (!detail.po_detail_id || detail.harga_satuan === "") return "—";
    return formatRupiah(
      Number(detail.harga_satuan || 0) - Number(detail.harga_rencana ?? 0)
    );
  };

  const isLockedFinalReceiptDetail = detail => (
    detail.has_receipt_record && Number(detail.qty_sisa || 0) <= 0
  );

  const receiptTotal = receiptForm.details.reduce(
    (total, detail) => total + (Number(detail.qty_diterima) || 0) * (Number(detail.harga_satuan) || 0),
    0,
  );

  const addReceiptExtra = () => {
    setReceiptForm(current => ({
      ...current,
      details: [...current.details, {
        po_detail_id: null,
        item_id: null,
        nama_item: "",
        satuan: "pcs",
        qty_diterima: "",
        harga_satuan: "",
      }],
    }));
  };

  const handleSubmitSupplierReceipt = async (final) => {
    const hasSupplierChanges = receiptForm.details.some(detail => (
      detail.po_detail_id
      && Number(detail.supplier_id) !== Number(receiptSupplierId)
    ));
    if (hasSupplierChanges) {
      setError("Simpan perubahan supplier terlebih dahulu. Setelah pemetaan diperbarui, buka supplier yang benar untuk mencatat nota.");
      return;
    }
    if (!final && receiptForm.details.some(detail => detail.shortage_action)) {
      setError("Keputusan sisa qty, termasuk stok gudang, hanya disimpan saat Konfirmasi final.");
      return;
    }
    const alreadyReceivedDetail = receiptForm.details.find(detail => (
      detail.po_detail_id
      && Number(detail.qty_diterima || 0) > 0
      && Number(detail.qty_sisa || 0) <= 0
    ));
    if (alreadyReceivedDetail) {
      setError(
        `${alreadyReceivedDetail.nama_item} sudah terpenuhi. `
        + `Sisa PO 0 ${alreadyReceivedDetail.satuan_po || alreadyReceivedDetail.satuan || ""}; `
        + "jangan catat ulang qty yang sudah dibeli."
      );
      return;
    }
    const overReceivedDetail = receiptForm.details.find(detail => (
      detail.po_detail_id
      && Math.round((Number(detail.qty_diterima) || 0) * 1000) / 1000
        > Math.round(Number(detail.qty_sisa ?? detail.qty_rencana ?? 0) * 1000) / 1000
    ));
    if (overReceivedDetail) {
      setError(
        `Qty nota ${overReceivedDetail.qty_diterima} ${overReceivedDetail.satuan_po || ""} `
        + `melebihi sisa PO ${overReceivedDetail.qty_sisa ?? 0} ${overReceivedDetail.satuan_po || ""}. `
        + `Qty PO yang sudah diterima (${overReceivedDetail.qty_diterima_sebelumnya ?? 0}) `
        + `${overReceivedDetail.satuan_po || ""} tidak perlu dimasukkan lagi.`
      );
      return;
    }
    const missingActualPrice = receiptForm.details.find(detail => (
      Number(detail.qty_diterima) > 0 && String(detail.harga_satuan).trim() === ""
    ));
    if (missingActualPrice) {
      setError(`Isi harga aktual pada nota untuk ${missingActualPrice.nama_item}.`);
      return;
    }
    if (final) {
      const unresolvedShortage = receiptForm.details.find(detail => {
        const shortage = detail.po_detail_id ? getReceiptShortage(detail) : 0;
        return shortage > 0 && (
          !detail.shortage_action
          || (detail.shortage_action === "transfer" && !detail.target_po_id)
        );
      });
      if (unresolvedShortage) {
        setError(`Pilih keputusan untuk sisa qty ${unresolvedShortage.nama_item}.`);
        return;
      }
    }
    try {
      const payload = {
        supplier_id: receiptSupplierId,
        tanggal_nota: receiptForm.tanggal_nota,
        nomor_nota: receiptForm.nomor_nota.trim() || null,
        details: receiptForm.details.map(detail => ({
          po_detail_id: detail.po_detail_id,
          item_id: detail.item_id,
          nama_item: detail.nama_item,
          satuan: detail.satuan,
          qty_diterima: Number(detail.qty_diterima) || 0,
          harga_satuan: Number(detail.harga_satuan) || 0,
          ...(final ? {
            shortage_action: detail.shortage_action || null,
            target_po_id: Number(detail.target_po_id) || null,
          } : {}),
        })),
      };
      const result = final
        ? await poApi.finalizeSupplierReceipt(id, payload)
        : await poApi.savePartialSupplierReceipt(id, payload);
      setSupplierReceiptStatus(result.data);
      setReceiptSupplierId(null);
      if (result.data.price_impacts?.length) {
        setPriceImpacts(result.data.price_impacts);
        setSelectedImpactPOs([]);
      }
      const savedSupplier = result.data.suppliers?.find(item => item.supplier_id === receiptSupplierId);
      showSuccess(final && savedSupplier?.receipt_status === "partial"
        ? "Nota tersimpan; baris yang dipilih menyusul tetap terbuka untuk nota berikutnya"
        : final
          ? "Nota supplier dikonfirmasi final; transaksi dan hutang diperbarui"
          : "Nota sebagian tersimpan; sisa qty dapat dikonfirmasi kemudian");
      if (po?.dapur_id && po?.tanggal_po) {
        const targetPOIds = [...new Set(
          payload.details
            .filter(detail => detail.shortage_action === "transfer" && detail.target_po_id)
            .map(detail => Number(detail.target_po_id))
        )];
        const affectedPOs = [
          po,
          ...targetPOIds.map(targetId => draftPurchaseOrders.find(target => target.id === targetId)).filter(Boolean),
        ];
        Promise.all(affectedPOs.map(affected =>
          jadwalPMApi.paguCheck(affected.dapur_id, affected.tanggal_po)
        ))
          .then(results => {
            setBudgetRechecks(results.map((result, index) => ({
              nomor_po: affectedPOs[index].nomor_po,
              data: result.data,
            })));
            setPaguInfo(results[0].data);
          })
          .catch(err => setError(err.response?.data?.detail || "Gagal memperbarui sisa pagu PO"));
        poApi.budgetBreakdown(po.dapur_id, po.tanggal_po)
          .then(result => setBudgetBreakdown(result.data))
          .catch(err => setError(err.response?.data?.detail || "Gagal memperbarui rincian pagu"));
      }
      load();
    } catch (err) {
      setError(err.response?.data?.detail || "Gagal menyimpan nota supplier");
    }
  };

  const handleDeletePO = async (permanent = false) => {
    const msg = permanent
      ? po?.status === "approved"
        ? "Hapus permanen PO approved ini? Estimasi hutang dan transaksi otomatis yang belum dikonfirmasi akan ikut dihapus. PO dengan transaksi aktual, pembayaran, invoice, surat jalan, atau realisasi tidak dapat dihapus."
        : "Apakah Anda yakin ingin menghapus permanen PO ini?"
      : "Apakah Anda yakin ingin membatalkan PO ini?";
    if (!confirm(msg)) return;
    try {
      await poApi.delete(id, permanent);
      router.push("/po");
    } catch (err) {
      setError(err.response?.data?.detail || "Gagal menghapus/membatalkan PO");
    }
  };

  const handleDeleteItem = async (detailId) => {
    if (!confirm("Hapus item ini dari PO?")) return;
    try {
      await poApi.deleteDetail(detailId);
      showSuccess("Item berhasil dihapus");
      load();
    } catch (err) {
      setError(err.response?.data?.detail || "Gagal menghapus item");
    }
  };

  const openTransactionEdit = async (transactionId) => {
    try {
      setError("");
      const { data } = await belanjaApi.get(transactionId);
      setEditingTransaction({
        id: data.id,
        supplier_id: String(data.supplier_id || ""),
        supplier_nama: data.supplier_nama || "",
        sync_po_qty: false,
        details: (data.details || []).map(detail => ({
          ...detail,
          qty_beli: String(detail.qty_beli ?? 0),
          harga_satuan: String(detail.harga_satuan ?? 0),
        })),
      });
    } catch (err) {
      setError(getApiErrorMessage(err, "Gagal memuat detail transaksi belanja"));
    }
  };

  const handleSaveTransactionEdit = async () => {
    if (!editingTransaction?.supplier_id) {
      setError("Pilih supplier transaksi");
      return;
    }
    const details = editingTransaction.details.map(detail => ({
      detail_id: detail.id,
      qty_beli: Number(detail.qty_beli),
      harga_satuan: Number(detail.harga_satuan),
    }));
    if (details.some(detail => !Number.isFinite(detail.qty_beli) || detail.qty_beli < 0)) {
      setError("Qty item harus berupa angka nol atau lebih");
      return;
    }
    if (details.some(detail => !Number.isFinite(detail.harga_satuan) || detail.harga_satuan < 0)) {
      setError("Harga item harus berupa angka nol atau lebih");
      return;
    }

    setSavingTransaction(true);
    try {
      await belanjaApi.updatePoTransaction(editingTransaction.id, id, {
        supplier_id: Number(editingTransaction.supplier_id),
        details,
        sync_po_qty: Boolean(editingTransaction.sync_po_qty),
      });
      setEditingTransaction(null);
      showSuccess(editingTransaction.sync_po_qty
        ? "Transaksi belanja dan Qty PO berhasil disesuaikan"
        : "Qty, harga, dan supplier transaksi berhasil diperbarui");
      load();
    } catch (err) {
      setError(getApiErrorMessage(err, "Gagal memperbarui transaksi belanja"));
    } finally {
      setSavingTransaction(false);
    }
  };

  const startEdit = (d) => {
    setEditingId(d.id);
    setEditNamaItem(d.nama_item_raw || d.item?.nama_item || "");
    setEditQty(d.qty);
    setEditHarga(d.harga_satuan);
    setEditHargaJual(d.harga_jual || d.harga_satuan);
    setEditHargaJualFixed(d.harga_jual || d.harga_satuan); // simpan fixed untuk non-admin
    setEditSatuan(d.satuan || "");
  };

  const cancelEdit = () => { setEditingId(null); setEditNamaItem(""); setEditQty(""); setEditHarga(""); setEditHargaJual(""); setEditHargaJualFixed(0); setEditSatuan(""); };

  const handleSaveEdit = async (detailId) => {
    const qty = parseFloat(editQty);
    const harga = parseFloat(editHarga);
    // Akuntan tidak bisa mengubah harga jual — gunakan nilai yang tersimpan
    const hjual = isAdmin ? parseFloat(editHargaJual) : editHargaJualFixed;
    if (!editNamaItem.trim()) { setError("Nama item tidak boleh kosong"); return; }
    if (isNaN(qty) || qty <= 0) { setError("Qty tidak valid"); return; }
    if (isNaN(harga) || harga < 0) { setError("Harga tidak valid"); return; }
    const payload = { nama_item_raw: editNamaItem.trim(), qty, harga_satuan: harga, harga_jual: hjual, satuan: editSatuan };
    try {
      await poApi.updateDetail(detailId, payload);
      cancelEdit();
      showSuccess("Item berhasil diperbarui");
      load();
    } catch (err) {
      const msg = getApiErrorMessage(err, "Gagal memperbarui item");
      if (
        err.response?.status === 409
        && msg.includes("Qty PO tidak boleh kurang dari qty yang sudah diterima supplier")
        && window.confirm(
          `${msg}\n\nSesuaikan juga qty pada transaksi belanja & hutang supplier menjadi ${qty} ${editSatuan || "unit"} (jika belum dibayar/direkonsiliasi) agar sisa dapat menyusul di PO lain?`
        )
      ) {
        try {
          await poApi.updateDetail(detailId, { ...payload, adjust_received_qty: true });
          cancelEdit();
          showSuccess("Qty PO, transaksi belanja, dan hutang supplier berhasil disesuaikan");
          load();
          return;
        } catch (retryErr) {
          setError(getApiErrorMessage(retryErr, "Gagal menyesuaikan qty PO dan transaksi belanja"));
          return;
        }
      }
      setError(msg);
    }
  };

  const handleMoveItem = async (index, direction) => {
    const details = [...(po?.details || [])];
    const nextIndex = index + direction;
    if (nextIndex < 0 || nextIndex >= details.length || reorderingItems) return;
    [details[index], details[nextIndex]] = [details[nextIndex], details[index]];
    setReorderingItems(true);
    try {
      await poApi.reorderDetails(id, details.map(detail => detail.id));
      showSuccess("Urutan item berhasil diperbarui");
      load();
    } catch (err) {
      setError(err.response?.data?.detail || "Gagal mengubah urutan item PO");
    } finally {
      setReorderingItems(false);
    }
  };

  const handleAddFromCatalog = async () => {
    if (!addCatalogItem || !addQty) { setError("Pilih item dan isi qty"); return; }
    setAddSaving(true);
    try {
      await poApi.addDetail(id, {
        item_id: addCatalogItem.item.id,
        supplier_id: addSupplierId ? Number(addSupplierId) : undefined,
        qty: parseFloat(addQty),
        harga_satuan: addCatalogItem.harga_beli,
        harga_jual: addCatalogItem.harga_jual,
        satuan: addCatalogItem.item.satuan,
        nama_item_raw: addCatalogItem.item.nama_item,
      });
      setAddCatalogItem(null);
      setAddSupplierId(null);
      setAddSupplierName("");
      setAddQty("");
      setAddSearch("");
      setShowAddItemModal(false);
      showSuccess("Item berhasil ditambahkan");
      load();
    } catch (err) {
      setError(getApiErrorMessage(err, "Gagal menambah item"));
    } finally { setAddSaving(false); }
  };

  const handleAddManual = async () => {
    if (!addManual.nama_item || !addManual.qty || !addManual.harga_satuan) {
      setError("Lengkapi nama item, qty, dan harga beli");
      return;
    }
    setAddSaving(true);
    const hargaBeli = parseFloat(addManual.harga_satuan);
    // Akuntan tidak mengisi harga jual — sistem hitung otomatis dari margin atau gunakan nilai admin
    const hargaJual = isAdmin && addManual.harga_jual
      ? parseFloat(addManual.harga_jual)
      : hargaBeli * (1 + margin / 100);
    try {
      await poApi.addDetail(id, {
        item_id: null,
        supplier_id: addManual.supplier_id ? Number(addManual.supplier_id) : undefined,
        qty: parseFloat(addManual.qty),
        harga_satuan: hargaBeli,
        harga_jual: hargaJual,
        satuan: addManual.satuan,
        nama_item_raw: addManual.nama_item,
      });
      setAddManual({ nama_item: "", satuan: "pcs", qty: "", harga_satuan: "", harga_jual: "", supplier_id: null, supplier_name: "" });
      setShowAddItemModal(false);
      showSuccess("Item manual berhasil ditambahkan");
      load();
    } catch (err) {
      setError(getApiErrorMessage(err, "Gagal menambah item manual"));
    } finally { setAddSaving(false); }
  };

  const handleGenerateInvoice = async () => {
    const pendingSupplierCount = Array.from(receiptStatusBySupplier.values())
      .filter(status => status !== "confirmed").length;
    if (pendingSupplierCount && !confirm(
      `${pendingSupplierCount} supplier belum mengonfirmasi nota. Generate invoice dari qty PO sekarang? Anda memilih untuk melanjutkan sebelum semua nota masuk.`
    )) return;
    setActionLoading(true);
    try {
      const payload = {
        ...invoiceForm,
        jatuh_tempo: invoiceForm.jatuh_tempo || null,
        allow_pending_receipts: pendingSupplierCount > 0,
      };
      const res = await invoiceApi.generate(id, payload);
      setShowInvoiceModal(false);
      router.push(`/invoice/${res.data.id}`);
    } catch (err) {
      setError(err.response?.data?.detail || "Gagal generate invoice");
      setActionLoading(false);
    }
  };

  const handleGenerateSJ = async () => {
    setActionLoading(true);
    try {
      const res = await sjApi.generate(id, sjForm);
      setShowSJModal(false);
      router.push(`/surat-jalan/${res.data.id}`);
    } catch (err) {
      setError(err.response?.data?.detail || "Gagal generate surat jalan");
      setActionLoading(false);
    }
  };

  const filteredCatalog = catalog.filter(h =>
    h.item.nama_item.toLowerCase().includes(addSearch.toLowerCase())
  );

  const totalHargaBeli = useMemo(() => {
    return po?.details?.reduce((acc, d) => {
      const qty = editingId === d.id ? (parseFloat(editQty) || 0) : Number(d.qty || 0);
      const hbeli = editingId === d.id ? (parseFloat(editHarga) || 0) : Number(d.harga_satuan || 0);
      return acc + (qty * hbeli);
    }, 0) || Number(po?.total_nilai || 0);
  }, [po?.details, po?.total_nilai, editingId, editQty, editHarga]);

  const totalHargaJual = useMemo(() => {
    return po?.details?.reduce((acc, d) => {
      const qty = editingId === d.id ? (parseFloat(editQty) || 0) : Number(d.qty || 0);
      const hjual = editingId === d.id
        ? (parseFloat(editHargaJual) || 0)
        : Number(d.harga_jual ?? d.harga_satuan ?? 0);
      return acc + (qty * hjual);
    }, 0) || 0;
  }, [po?.details, editingId, editQty, editHargaJual]);

  const estimasiKeuntungan = useMemo(() => totalHargaJual - totalHargaBeli, [totalHargaJual, totalHargaBeli]);

  if (loading) return (
    <div className="loading-overlay"><div className="spinner" style={{ width: 32, height: 32 }}></div></div>
  );

  if (!po) return (
    <div className="card">
      <div className="empty-state">
        <div className="empty-state-icon">❌</div>
        <div className="empty-state-title">PO tidak ditemukan</div>
        <Link href="/po" className="btn btn-primary" style={{ marginTop: 16 }}>← Kembali</Link>
      </div>
    </div>
  );

  const isDraft = po.status === "draft";
  const canEditItems = po.status !== "cancelled" && user?.role !== "auditor";

  // Pagu info display
  const sisaMingguan = paguInfo ? Number(paguInfo.sisa_limit_mingguan) : null;
  const limitMingguan = paguInfo ? Number(paguInfo.limit_mingguan) : null;
  const terpakaiMingguan = paguInfo ? Number(paguInfo.terpakai_mingguan) : null;
  const overMingguan = limitMingguan > 0 && po.total_nilai > (sisaMingguan + po.total_nilai - 0); // simplified: total_nilai vs limit
  const supplierReceiptRows = supplierReceiptStatus?.suppliers || [];
  const receiptStatusBySupplier = new Map(
    supplierReceiptRows.map(supplier => [
      String(supplier.supplier_id),
      supplier.receipt_status || "pending",
    ])
  );
  (purchaseHealth?.transactions || []).forEach(transaction => {
    if (
      transaction.supplier_id != null
      && (transaction.estimasi || transaction.receipt_status !== "pending")
      && !receiptStatusBySupplier.has(String(transaction.supplier_id))
    ) {
      receiptStatusBySupplier.set(
        String(transaction.supplier_id),
        transaction.receipt_status || "pending",
      );
    }
  });
  const supplierReceiptTotal = receiptStatusBySupplier.size;
  const supplierReceiptFinal = Array.from(receiptStatusBySupplier.values())
    .filter(status => status === "confirmed").length;
  const hasOpenSupplierReceipt = supplierReceiptRows.some(
    supplier => supplier.receipt_status !== "confirmed" && supplier.has_remaining_qty
  );
  const receiptSupplierByDetail = new Map();
  const receiptDetailByPoDetail = new Map();
  supplierReceiptRows.forEach(supplier => {
    supplier.details.forEach(detail => {
      const detailId = Number(detail.po_detail_id);
      const existingSupplier = receiptSupplierByDetail.get(detailId);
      const existingDetail = receiptDetailByPoDetail.get(detailId);
      const currentRemaining = Number(detail.qty_sisa_nota ?? detail.qty_sisa ?? 0);
      const existingRemaining = Number(existingDetail?.qty_sisa_nota ?? existingDetail?.qty_sisa ?? 0);
      const preferCurrent = !existingSupplier
        || (currentRemaining > 0 && existingRemaining <= 0)
        || (
          (currentRemaining > 0) === (existingRemaining > 0)
          && existingSupplier.receipt_status === "confirmed"
          && supplier.receipt_status !== "confirmed"
        );
      if (preferCurrent) {
        receiptSupplierByDetail.set(detailId, supplier);
        receiptDetailByPoDetail.set(detailId, detail);
      }
    });
  });
  const mappedSupplierByDetail = new Map(
    (supplierReceiptStatus?.item_supplier_preferences || []).map(item => [
      Number(item.po_detail_id),
      item,
    ])
  );
  const hasRemainingUnpurchasedQty = (purchaseHealth?.items || []).some(item => (
    Number(item.qty_sisa || 0) > Number(item.qty_tidak_dibeli_stok_gudang || 0)
  ));
  const canPrepareSupplierReceipts = canManageSupplierReceipts
    && Boolean(supplierReceiptStatus)
    && hasRemainingUnpurchasedQty
    && ["approved", "delivered", "invoiced"].includes(po.status);
  const changedReceiptSupplierCount = receiptForm.details.filter(detail => (
    detail.po_detail_id
    && Number(detail.supplier_id) !== Number(receiptSupplierId)
  )).length;
  const invoiceExists = (purchaseHealth?.invoices || []).length > 0;
  const workflowSteps = [
    { label: "Pagu OK", done: !paguInfo || (!paguInfo.over_harian && !paguInfo.over_mingguan) },
    { label: "PO draft", done: po.status !== "draft" },
    { label: "Approved", done: ["approved", "delivered", "invoiced"].includes(po.status) },
    {
      label: hasRemainingUnpurchasedQty && supplierReceiptTotal === 0
        ? "Nota (belum dicatat)"
        : `Nota (${supplierReceiptFinal}/${supplierReceiptTotal})`,
      done: Boolean(supplierReceiptStatus)
        && !hasRemainingUnpurchasedQty
        && (supplierReceiptTotal === 0 || supplierReceiptFinal === supplierReceiptTotal),
    },
    { label: "Invoice", done: invoiceExists || po.status === "invoiced" },
  ];
  const marginWarningsByPO = priceImpacts.reduce((grouped, impact) => {
    (impact.margin_warnings || []).forEach(warning => {
      grouped[warning.po_id] = grouped[warning.po_id] || [];
      grouped[warning.po_id].push(warning);
    });
    return grouped;
  }, {});

  const handleSyncHarga = async () => {
    setSyncing(true);
    try {
      await poApi.syncHarga(id);
      showSuccess("Harga jual berhasil disinkronkan dengan Master Harga!");
      load();
    } catch (err) {
      setError(err.response?.data?.detail || "Gagal menyinkronkan harga jual");
    } finally {
      setSyncing(false);
    }
  };

  const handleApplyPriceImpacts = async () => {
    const receiptId = priceImpacts[0]?.receipt_id;
    if (!receiptId || selectedImpactPOs.length === 0) return;
    setApplyingPriceImpacts(true);
    try {
      const result = await poApi.applyPriceImpact({
        receipt_id: receiptId,
        po_ids: selectedImpactPOs,
      });
      showSuccess(result.data.message);
      setPriceImpacts([]);
      setSelectedImpactPOs([]);
      load();
    } catch (err) {
      setError(err.response?.data?.detail || "Gagal memperbarui estimasi harga PO terdampak");
    } finally {
      setApplyingPriceImpacts(false);
    }
  };

  const handleSyncImpactedSalesPrice = async (targetPOId, itemIds) => {
    try {
      await poApi.syncSalesPrices(targetPOId, itemIds);
      showSuccess("Harga jual diperbarui manual dari Master Harga; harga beli tidak diubah.");
      if (Number(targetPOId) === Number(id)) load();
    } catch (err) {
      setError(err.response?.data?.detail || "Gagal menyinkronkan harga jual dari Master Harga");
    }
  };

  return (
    <div>
      <style>{`
        .edit-input { padding: 4px 8px; border: 1.5px solid #6366f1; border-radius: 6px; font-size: 13px; width: 80px; }
        .item-row-editing { background: rgba(99,102,241,0.04); }
        .supplier-mapping-list { display: grid; grid-template-columns: minmax(0, 1fr); gap: 8px; width: 100%; }
        .supplier-mapping-card { display: grid; gap: 8px; min-width: 0; padding: 12px; background: white; border: 1px solid #fcd34d; border-radius: 10px; }
        .supplier-mapping-card .form-control { width: 100%; min-width: 0; }
      `}</style>

      <div className="page-header">
        <div>
          <div style={{ display: "flex", alignItems: "center", gap: 12, marginBottom: 4 }}>
            <Link href="/po" style={{ color: "var(--color-muted)", textDecoration: "none", fontSize: 13 }}>
              ← Daftar PO
            </Link>
          </div>
          <h1 className="page-title">{po.nomor_po}</h1>
          <div style={{ display: "flex", gap: 8, marginTop: 6, alignItems: "center" }}>
            <StatusBadge status={po.status} />
            <span style={{ color: "var(--color-muted)", fontSize: 13 }}>{po.dapur?.nama}</span>
            <span style={{ color: "var(--color-muted)", fontSize: 13 }}>·</span>
            <span style={{ color: "var(--color-muted)", fontSize: 13 }}>{formatDate(po.tanggal_po)}</span>
          </div>
        </div>
        <div style={{ display: "flex", gap: 10 }}>
          {isAdmin && (
            <button className="btn btn-outline" onClick={handleSyncHarga} disabled={syncing} title="Sync harga jual sesuai Master Harga terbaru">
              {syncing ? "🔄 Syncing..." : "🔄 Sync Harga Master"}
            </button>
          )}
          {canEditItems && (
            <button className="btn btn-primary" onClick={() => { setShowAddItemModal(true); setError(""); }}>
              + Tambah Item
            </button>
          )}
          {isDraft && !isAuditor && (
            <>
              {canApprove && (
                <button className="btn btn-success" onClick={handleApprove}>✓ Approve PO</button>
              )}
              {user?.role !== "auditor" && <button className="btn btn-ghost" onClick={() => handleDeletePO(false)} style={{ color: "#dc2626" }}>✕ Batalkan PO</button>}
            </>
          )}
          {po.status === "cancelled" && ["super_admin", "admin", "admin_koperasi"].includes(user?.role) && (
            <button className="btn btn-ghost" onClick={() => handleDeletePO(true)} style={{ color: "#dc2626" }}>🗑 Hapus Permanen</button>
          )}
          {po.status === "approved" && canDeletePO && (
            <button className="btn btn-ghost" onClick={() => handleDeletePO(true)} style={{ color: "#dc2626" }}>🗑 Hapus PO Approved</button>
          )}
          {["approved", "delivered"].includes(po.status) && !isAuditor && (
            <button className="btn btn-primary" onClick={() => setShowSJModal(true)}>🚚 Buat Surat Jalan</button>
          )}
          {["approved", "delivered"].includes(po.status) && !isAuditor && (
            <button className="btn btn-warning" onClick={() => setShowInvoiceModal(true)}>🧾 Generate Invoice</button>
          )}
        </div>
      </div>

      <section className="card" style={{ marginBottom: 16 }}>
        <div className="card-title" style={{ marginBottom: 12 }}>Alur PO</div>
        <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 8 }}>
          {workflowSteps.map((step, index) => (
            <div key={step.label} style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <span style={{
                padding: "6px 10px",
                borderRadius: 999,
                background: step.done ? "#dcfce7" : "#f1f5f9",
                color: step.done ? "#166534" : "#64748b",
                fontSize: 12,
                fontWeight: 700,
              }}>
                {step.done ? "✓ " : `${index + 1}. `}{step.label}
              </span>
              {index < workflowSteps.length - 1 && <span style={{ color: "#94a3b8" }}>→</span>}
            </div>
          ))}
          {po.status === "draft" && canApprove && (
            <button className="btn btn-success btn-sm" onClick={handleApprove}>Approve</button>
          )}
          {["approved", "delivered", "invoiced"].includes(po.status) && hasOpenSupplierReceipt && (
            <button className="btn btn-primary btn-sm" onClick={() => openSupplierReceipt(
              supplierReceiptRows.find(supplier => supplier.receipt_status !== "confirmed" && supplier.has_remaining_qty)
            )}>Catat nota belanja</button>
          )}
          {["approved", "delivered"].includes(po.status) && !invoiceExists && (
            <button className="btn btn-warning btn-sm" onClick={() => setShowInvoiceModal(true)}>Generate invoice</button>
          )}
        </div>
      </section>

      {error && <div className="alert alert-error" style={{ marginBottom: 12 }}>{error}<button onClick={() => setError("")} style={{ float: "right", background: "none", border: "none", cursor: "pointer" }}>✕</button></div>}
      {success && <div className="alert alert-success" style={{ marginBottom: 12 }}>{success}</div>}

      {/* Pagu Info */}
      {paguInfo && paguInfo.jadwal_ada && (
        <div className="card" style={{ marginBottom: 16, borderLeft: `4px solid ${paguInfo.over_mingguan ? "#ef4444" : paguInfo.over_harian ? "#f59e0b" : "var(--color-primary)"}` }}>
          <div style={{ display: "flex", gap: 32, flexWrap: "wrap", fontSize: 13 }}>
            <div>
              <div style={{ color: "var(--color-muted)", fontWeight: 600, fontSize: 11, textTransform: "uppercase", marginBottom: 2 }}>Pagu Harian</div>
              <div style={{ fontWeight: 700 }}>{formatRupiah(paguInfo.pagu_harian)}</div>
              <div style={{ color: paguInfo.over_harian ? "#ef4444" : "var(--color-muted)" }}>
                Terpakai: {formatRupiah(paguInfo.terpakai_harian)} · Sisa: {formatRupiah(paguInfo.sisa_pagu_harian)}
                {paguInfo.over_harian && <span style={{ color: "#ef4444", fontWeight: 700 }}> ⚠️ Over</span>}
              </div>
            </div>
            <div>
              <div style={{ color: "var(--color-muted)", fontWeight: 600, fontSize: 11, textTransform: "uppercase", marginBottom: 2 }}>Limit Mingguan</div>
              <div style={{ fontWeight: 700 }}>{formatRupiah(paguInfo.limit_mingguan)}</div>
              <div style={{ color: paguInfo.over_mingguan ? "#ef4444" : "var(--color-muted)" }}>
                Terpakai: {formatRupiah(paguInfo.terpakai_mingguan)} · Sisa: {formatRupiah(paguInfo.sisa_limit_mingguan)}
                {paguInfo.over_mingguan && <span style={{ color: "#ef4444", fontWeight: 700 }}> 🚫 Melebihi Limit</span>}
              </div>
            </div>
          </div>
        </div>
      )}
      {budgetBreakdown && (
        <div className="alert alert-info" style={{ marginBottom: 16 }}>
          Pagu diperbarui setelah keputusan qty: total harian {formatRupiah(budgetBreakdown.total_budget_pm)}
          {" "}({formatRupiah(budgetBreakdown.budget_kecil)} porsi kecil + {formatRupiah(budgetBreakdown.budget_besar)} porsi besar).
          {budgetRechecks.map(result => (
            <div key={result.nomor_po}>
              {result.nomor_po}: sisa pagu minggu {formatRupiah(result.data.sisa_limit_mingguan)}
              {result.data.over_mingguan ? " (melewati limit)" : ""}.
            </div>
          ))}
        </div>
      )}

      {canViewPurchaseHealth && supplierReceiptStatus?.unresolved?.length > 0 && (
        <section className="card" style={{ marginBottom: 16 }}>
          <div className="card-title" style={{ marginBottom: 8 }}>Pilih supplier untuk nota</div>
          <div className="alert alert-warning" style={{ marginBottom: 0, display: "block" }}>
            <div style={{ marginBottom: 8 }}>
              Ada item PO yang perlu ditinjau sebelum nota dapat dicatat.
            </div>
            <div className="supplier-mapping-list">
              {supplierReceiptStatus.unresolved.map(item => (
                <div key={item.po_detail_id ?? item.nama_item} className="supplier-mapping-card">
                  <strong style={{ fontSize: 13 }}>{item.nama_item}</strong>
                  {item.alasan ? (
                    <span style={{ color: "#92400e", fontSize: 12 }}>{item.alasan}</span>
                  ) : canManageSupplierReceipts && po.status !== "cancelled" ? (
                    <>
                      <span style={{ color: "var(--color-muted)", fontSize: 12 }}>
                        Pilih supplier untuk item ini. Setelah disimpan, form nota supplier akan langsung dibuka.
                      </span>
                      {!item.item_id && (
                        <span style={{ fontSize: 12, color: "var(--color-muted)" }}>
                          Item ini belum terhubung ke Master Item; supplier tetap disimpan khusus untuk baris PO ini.
                        </span>
                      )}
                      <SupplierPicker
                        compact
                        suppliers={supplierList}
                        value={selectedSupplierByDetail[item.po_detail_id] || ""}
                        allowCreate={canManageSupplierReceipts}
                        placeholder="Pilih atau tambah supplier..."
                        onChange={supplierId => setSelectedSupplierByDetail(current => ({
                          ...current,
                          [item.po_detail_id]: supplierId || "",
                        }))}
                        onSupplierCreated={handleSupplierCreated}
                      />
                      <button className="btn btn-primary btn-sm" style={{ width: "100%", justifyContent: "center" }} onClick={() => saveSupplierMapping(item)}>Simpan supplier</button>
                    </>
                  ) : canManageSupplierReceipts ? (
                    <span style={{ fontSize: 12, color: "var(--color-muted)" }}>PO dibatalkan; supplier tidak dapat dipetakan.</span>
                  ) : null}
                </div>
              ))}
            </div>
          </div>
        </section>
      )}

      {canManageSupplierReceipts && supplierReceiptStatus && receiptSupplierId != null && (
        <section id="supplier-receipts" className="card" style={{ marginBottom: 16 }}>
          {supplierReceiptStatus.suppliers.map(supplier => (
            <div key={supplier.supplier_id}>
              {receiptSupplierId === supplier.supplier_id && canManageSupplierReceipts && (
                <div id="supplier-receipt-form" style={{ marginTop: 12, padding: 12, background: "var(--color-bg)", borderRadius: 8 }}>
                  <div style={{ fontWeight: 700, marginBottom: 10 }}>
                    Catat nota aktual · {supplier.supplier_nama}
                  </div>
                  <div className="alert alert-info" style={{ marginBottom: 10 }}>
                    Isi qty dan harga aktual dengan satuan PO yang tertera. Sistem tidak mengonversi satuan; jika satuan nota berbeda, koreksi PO terlebih dahulu. Total nota dihitung langsung dari qty × harga satuan.
                  </div>
                  {receiptForm.details.some(detail => (
                    detail.po_detail_id && Number(detail.harga_rencana || 0) <= 0
                  )) && (
                    <div className="alert alert-warning" style={{ marginBottom: 10 }}>
                      Harga beli rencana belum tersedia untuk sebagian item. Isi harga sesuai nota aktual.
                    </div>
                  )}
                  <div className="alert alert-warning" style={{ marginBottom: 10 }}>
                    Supplier dapat dikoreksi per item. Menyimpan perubahan akan memindahkan estimasi item ke supplier baru dan menjadikannya default untuk dapur ini pada PO berikutnya. Setelah itu, buka supplier yang benar untuk mencatat notanya.
                  </div>
                  <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10, marginBottom: 10 }}>
                    <label className="form-group">
                      <span className="form-label">Tanggal nota</span>
                      <input className="form-control" type="date" value={receiptForm.tanggal_nota}
                        onChange={event => setReceiptForm(current => ({ ...current, tanggal_nota: event.target.value }))} />
                    </label>
                    <label className="form-group">
                      <span className="form-label">Nomor nota supplier (opsional)</span>
                      <input className="form-control" placeholder="Kosongkan untuk dibuat otomatis" value={receiptForm.nomor_nota}
                        onChange={event => setReceiptForm(current => ({ ...current, nomor_nota: event.target.value }))} />
                    </label>
                  </div>
                  <div className="table-wrapper">
                    <table>
                      <thead><tr><th>Item</th><th>Qty rencana PO</th><th>Harga rencana / unit</th><th>Diterima</th><th>Sisa PO</th><th>Qty nota (satuan PO)</th><th>Harga aktual / unit</th><th>Selisih / unit</th><th>Status</th><th>Keputusan sisa</th></tr></thead>
                      <tbody>
                        {receiptForm.details.map((detail, index) => (
                          <tr key={`${detail.po_detail_id || "extra"}-${index}`}>
                            <td>
                              {detail.po_detail_id ? (
                                <div style={{ minWidth: 180 }}>
                                  <div style={{ fontWeight: 600, marginBottom: 6 }}>{detail.nama_item}</div>
                                  <div style={{ display: "grid", gap: 4 }}>
                                    <span style={{ fontSize: 11, color: "var(--color-muted)" }}>Supplier aktual item</span>
                                    <SupplierPicker
                                      compact
                                      suppliers={supplierList}
                                      value={detail.supplier_id || ""}
                                      fallbackName={detail.supplier_nama || "Supplier saat ini"}
                                      disabled={savingReceiptMappings
                                        || isLockedFinalReceiptDetail(detail)
                                        || Number(detail.qty_diterima_sebelumnya || 0) > 0}
                                      allowCreate={canManageSupplierReceipts}
                                      placeholder="Pilih atau tambah supplier..."
                                      onChange={supplierId => updateReceiptDetail(index, {
                                        supplier_id: supplierId ? String(supplierId) : "",
                                      })}
                                      onSupplierCreated={handleSupplierCreated}
                                    />
                                  </div>
                                  {isLockedFinalReceiptDetail(detail) ? (
                                    <small style={{ display: "block", color: "var(--color-muted)", marginTop: 4 }}>
                                      Baris ini sudah dicatat pada nota final.
                                    </small>
                                  ) : Number(detail.qty_diterima_sebelumnya || 0) > 0 && (
                                    <small style={{ display: "block", color: "var(--color-muted)", marginTop: 4 }}>
                                      Supplier dikunci karena qty aktual item ini sudah tercatat.
                                    </small>
                                  )}
                                </div>
                              ) : (
                                <input className="form-control" placeholder="Nama item tambahan" value={detail.nama_item}
                                  onChange={event => updateReceiptDetail(index, { nama_item: event.target.value })} />
                              )}
                            </td>
                            <td>{detail.qty_rencana ?? "—"} {detail.satuan_po || detail.satuan || ""}</td>
                            <td>{detail.po_detail_id ? formatRupiah(detail.harga_rencana ?? detail.harga_satuan) : "—"}</td>
                            <td>{detail.qty_diterima_sebelumnya ?? "—"} {detail.po_detail_id ? detail.satuan_po || detail.satuan || "" : ""}</td>
                            <td>{detail.qty_sisa ?? "—"} {detail.satuan_po || detail.satuan || ""}</td>
                            <td style={{ minWidth: 120 }}>
                              <input className="form-control" type="number" min="0"
                                disabled={detail.po_detail_id
                                  && (isLockedFinalReceiptDetail(detail) || Number(detail.qty_sisa || 0) <= 0)}
                                max={detail.po_detail_id ? Number(detail.qty_sisa || 0) : undefined}
                                step="0.001" placeholder="Qty nota" value={detail.qty_diterima}
                                onChange={event => updateReceiptDetail(index, {
                                  qty_diterima: event.target.value,
                                  shortage_action: "",
                                  target_po_id: "",
                                })} />
                              {detail.po_detail_id ? (
                                <small style={{ display: "block", color: "var(--color-muted)", marginTop: 4 }}>
                                  {detail.satuan_po || detail.satuan || "Satuan PO"}
                                </small>
                              ) : (
                                <input className="form-control" type="text" maxLength="20" placeholder="Satuan"
                                  value={detail.satuan || ""}
                                  onChange={event => updateReceiptDetail(index, { satuan: event.target.value })}
                                  style={{ marginTop: 4 }} />
                              )}
                            </td>
                            <td><input className="form-control" type="number" min="0" step="0.01" placeholder="Harga aktual"
                              disabled={detail.po_detail_id
                                && (isLockedFinalReceiptDetail(detail) || Number(detail.qty_sisa || 0) <= 0)}
                              value={detail.harga_satuan}
                              onChange={event => updateReceiptDetail(index, { harga_satuan: event.target.value })} /></td>
                            <td>{getReceiptPriceDifference(detail)}</td>
                            <td>{!detail.po_detail_id
                              ? "Tambahan"
                              : isLockedFinalReceiptDetail(detail)
                                ? detail.shortage_action === "stock"
                                  ? "Terpenuhi dari stok gudang"
                                  : "Sudah dicatat pada nota final"
                              : Number(detail.qty_tidak_dibeli_stok_gudang || 0) > 0
                                && Number(detail.qty_sisa || 0) <= 0
                                ? "Terpenuhi dari stok gudang"
                              : Number(detail.qty_sisa || 0) <= 0
                                ? "PO terpenuhi"
                                : Number(detail.qty_diterima) <= 0
                                  ? "Belum"
                                : (Number(detail.qty_diterima) || 0) < Number(detail.qty_sisa || 0)
                                  ? "Sebagian"
                                  : "Selesai"}</td>
                            <td>
                              {detail.po_detail_id
                                && !isLockedFinalReceiptDetail(detail)
                                && getReceiptShortage(detail) > 0 ? (
                                <div style={{ minWidth: 180 }}>
                                  <select className="form-control" value={detail.shortage_action || ""}
                                    onChange={event => updateReceiptDetail(index, {
                                      shortage_action: event.target.value,
                                      target_po_id: "",
                                    })}>
                                    <option value="">Pilih keputusan</option>
                                    <option value="cancel">Final / batal sisa</option>
                                    <option value="follow_up">Menyusul</option>
                                    <option value="transfer">Pindah ke PO berikutnya</option>
                                    <option value="stock">Tidak dibeli (stok gudang; PO tetap)</option>
                                  </select>
                                  {detail.shortage_action === "transfer" && (
                                    <select className="form-control" style={{ marginTop: 6 }}
                                      value={detail.target_po_id || ""}
                                      onChange={event => updateReceiptDetail(index, { target_po_id: event.target.value })}>
                                      <option value="">Pilih PO draft tujuan</option>
                                      {draftPurchaseOrders
                                        .filter(target => target.id !== Number(id) && target.tanggal_po > po.tanggal_po)
                                        .map(target => (
                                          <option key={target.id} value={target.id}>
                                            {target.nomor_po} · {target.tanggal_po}
                                          </option>
                                        ))}
                                    </select>
                                  )}
                                  <small style={{ display: "block", color: "var(--color-muted)", marginTop: 4 }}>
                                    Kurang {getReceiptShortage(detail)} {detail.satuan_po || detail.satuan || ""}
                                  </small>
                                  {detail.shortage_action === "stock" && (
                                    <small style={{ display: "block", color: "#166534", marginTop: 4 }}>
                                      Qty PO tetap {detail.qty_rencana} {detail.satuan_po || detail.satuan}; pembelian aktual {detail.qty_diterima} {detail.satuan}.
                                    </small>
                                  )}
                                </div>
                              ) : detail.po_detail_id ? "—" : "Item tambahan"}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, flexWrap: "wrap", marginTop: 12, padding: 12, borderRadius: 8, background: "#f8fafc" }}>
                    <span style={{ fontSize: 13, color: "var(--color-muted)" }}>
                      Total nota sementara · qty × harga aktual per satuan
                    </span>
                    <strong style={{ fontSize: 18 }}>{formatRupiah(receiptTotal)}</strong>
                  </div>
                  <div style={{ display: "flex", flexWrap: "wrap", gap: 8, marginTop: 10 }}>
                    {changedReceiptSupplierCount > 0 && (
                      <button
                        type="button"
                        className="btn btn-primary btn-sm"
                        disabled={savingReceiptMappings}
                        onClick={saveReceiptSupplierMappings}
                      >
                        {savingReceiptMappings
                          ? "Menyimpan pemetaan..."
                          : `Simpan supplier & default untuk ${changedReceiptSupplierCount} item`}
                      </button>
                    )}
                    <button type="button" className="btn btn-ghost btn-sm" onClick={fillReceiptAsPlanned}>Sesuai rencana semua</button>
                    <button type="button" className="btn btn-ghost btn-sm" onClick={addReceiptExtra}>+ Item tambahan pada nota</button>
                    <button type="button" className="btn btn-ghost btn-sm" onClick={() => handleSubmitSupplierReceipt(false)}>Simpan sebagai sebagian</button>
                    <button type="button" className="btn btn-primary btn-sm" onClick={() => handleSubmitSupplierReceipt(true)}>Konfirmasi final</button>
                    <button type="button" className="btn btn-ghost btn-sm" onClick={() => setReceiptSupplierId(null)}>Batal</button>
                  </div>
                </div>
              )}
            </div>
          ))}
        </section>
      )}

      {canViewPurchaseHealth && purchaseHealth && (
        <section className="card" style={{ marginBottom: 16, borderLeft: `4px solid ${purchaseHealth.checks.some(check => check.jenis === "error") ? "#ef4444" : purchaseHealth.checks.length ? "#f59e0b" : "#22c55e"}` }}>
          <div className="card-title" style={{ marginBottom: 12 }}>🔎 Pemeriksaan PO, Invoice & Belanja</div>
          {canPrepareSupplierReceipts && (
            <div className="alert alert-warning" style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, flexWrap: "wrap", marginBottom: 12 }}>
              <span>
                Masih ada sisa PO. Siapkan atau sinkronkan estimasi agar setiap supplier memiliki form nota; qty baru dihitung terbeli setelah nota PO ini dicatat.
              </span>
              <button type="button" className="btn btn-primary btn-sm" onClick={handleSyncSupplierReceipts} disabled={syncingSupplierReceipts}>
                {syncingSupplierReceipts ? "Menyiapkan..." : "Siapkan pencatatan nota"}
              </button>
            </div>
          )}
          {purchaseHealth.transactions.some(transaction => transaction.estimasi) && (
            <div className="alert alert-info" style={{ marginBottom: 12 }}>
              Transaksi berlabel ESTIMASI adalah sisa rencana yang belum tercatat sebagai pembelian aktual. Nilai estimasi mengikuti qty PO tersisa dan bukan nilai nota supplier.
            </div>
          )}
          {purchaseHealth.checks.length > 0 && (
            <div style={{ display: "grid", gap: 6, marginBottom: 14 }}>
              {purchaseHealth.checks.map((check, index) => (
                <div key={`${check.kode}-${index}`} className={`alert ${check.jenis === "error" ? "alert-error" : "alert-warning"}`} style={{ margin: 0 }}>
                  {check.pesan}
                </div>
              ))}
            </div>
          )}
          {purchaseHealth.checks.length === 0 && (
            <div style={{ color: "#166534", fontSize: 13, marginBottom: 12 }}>✓ Tidak ditemukan anomali pada alokasi pembelian dan total invoice.</div>
          )}

          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(180px, 1fr))", gap: 10, marginBottom: 14 }}>
            {purchaseHealth.items.map(item => {
              const remainingQty = Math.max(
                Number(item.qty_sisa || 0) - Number(item.qty_tidak_dibeli_stok_gudang || 0),
                0
              );
              const receiptSupplier = receiptSupplierByDetail.get(Number(item.po_detail_id));
              const receiptDetail = receiptDetailByPoDetail.get(Number(item.po_detail_id));
              const mappedSupplier = mappedSupplierByDetail.get(Number(item.po_detail_id));
              const receiptAlreadyRecorded = Boolean(receiptDetail?.has_receipt_record);
              return (
                <div key={item.po_detail_id} style={{ padding: 10, background: ["lengkap", "selesai_stok_gudang"].includes(item.status) ? "#f0fdf4" : "#fffbeb", borderRadius: 8, fontSize: 12 }}>
                  <div style={{ fontWeight: 700 }}>{item.nama_item}</div>
                  <div style={{ color: "var(--color-muted)", marginTop: 4 }}>
                    Terbeli {item.qty_terbeli}/{item.qty_rencana} {item.satuan || ""}
                  </div>
                  {item.qty_tidak_dibeli_stok_gudang > 0 && (
                    <div style={{ color: "#166534" }}>
                      Tidak dibeli (stok gudang): {item.qty_tidak_dibeli_stok_gudang} {item.satuan || ""}
                    </div>
                  )}
                  {remainingQty > 0 && (
                    <>
                      <div style={{ color: "#b45309" }}>
                        Sisa belum dibeli: {remainingQty} {item.satuan || ""}
                      </div>
                      <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginTop: 8 }}>
                        {canManageSupplierReceipts
                          && receiptSupplier?.has_remaining_qty
                          && (
                            receiptSupplier.receipt_status !== "confirmed"
                            || !receiptAlreadyRecorded
                            || Number(item.qty_terbeli || 0) <= 0
                          ) && (
                          <button type="button" className="btn btn-primary btn-sm" onClick={() => openSupplierReceipt(receiptSupplier)}>
                            Catat nota ({receiptSupplier.supplier_nama})
                          </button>
                        )}
                        {canManageSupplierReceipts
                          && po.status !== "cancelled"
                          && receiptSupplier && (
                          <button
                            type="button"
                            className="btn btn-ghost btn-sm"
                            onClick={() => {
                              const nextOpen = changingSupplierDetailId === item.po_detail_id ? null : item.po_detail_id;
                              setChangingSupplierDetailId(nextOpen);
                              if (nextOpen != null) {
                                setSelectedSupplierByDetail(current => ({
                                  ...current,
                                  [item.po_detail_id]: current[item.po_detail_id] || String(receiptSupplier.supplier_id || ""),
                                }));
                              }
                            }}
                          >
                            {changingSupplierDetailId === item.po_detail_id
                              ? "Batal ganti"
                              : Number(item.qty_terbeli || 0) > 0
                                ? `Supplier sisa (${remainingQty})`
                                : "Ganti supplier"}
                          </button>
                        )}
                        {receiptSupplier?.receipt_status === "confirmed"
                          && receiptSupplier.has_remaining_qty
                          && receiptAlreadyRecorded
                          && Number(item.qty_terbeli || 0) > 0
                          && isAdmin && (
                          <button
                            type="button"
                            className="btn btn-primary btn-sm"
                            onClick={() => openTransactionEdit(receiptSupplier.transaksi_id)}
                          >
                            Edit qty nota final
                          </button>
                        )}
                        {receiptSupplier?.receipt_status === "confirmed"
                          && receiptSupplier.has_remaining_qty
                          && receiptAlreadyRecorded
                          && Number(item.qty_terbeli || 0) > 0
                          && !isAdmin && (
                          <span style={{ color: "var(--color-muted)", alignSelf: "center" }}>
                            Nota final sudah dicatat; hubungi admin untuk koreksi qty
                          </span>
                        )}
                        {isAdmin && (
                          <Link
                            className="btn btn-ghost btn-sm"
                            href={{ pathname: "/po/pemeriksaan", query: { search: item.nama_item } }}
                          >
                            Cocokkan transaksi
                          </Link>
                        )}
                      </div>
                      {canManageSupplierReceipts
                        && po.status !== "cancelled"
                        && (!receiptSupplier || changingSupplierDetailId === item.po_detail_id) && (
                        <div style={{ marginTop: 8, padding: 8, background: "rgba(255,255,255,0.85)", borderRadius: 8, border: "1px solid #fde68a", display: "grid", gap: 6 }}>
                          <div style={{ fontSize: 11, fontWeight: 700, color: "#92400e" }}>
                            {receiptSupplier && Number(item.qty_terbeli || 0) > 0
                              ? `Arahkan sisa ${remainingQty} ${item.satuan || ""} ke supplier lain (nota yang sudah dicatat tetap):`
                              : receiptSupplier
                                ? "Pindahkan ke supplier lain & catat nota:"
                                : mappedSupplier?.supplier_nama
                                  ? `Supplier ${mappedSupplier.supplier_nama} siap dipetakan:`
                                  : "Pilih atau tambah supplier untuk catat nota:"}
                          </div>
                          <SupplierPicker
                            compact
                            suppliers={supplierList}
                            value={selectedSupplierByDetail[item.po_detail_id] ?? (mappedSupplier?.supplier_id ? String(mappedSupplier.supplier_id) : "")}
                            fallbackName={mappedSupplier?.supplier_nama || ""}
                            allowCreate={canManageSupplierReceipts}
                            placeholder="Cari / buat supplier baru..."
                            onChange={supplierId => setSelectedSupplierByDetail(current => ({
                              ...current,
                              [item.po_detail_id]: supplierId ? String(supplierId) : "",
                            }))}
                            onSupplierCreated={handleSupplierCreated}
                          />
                          <button
                            type="button"
                            className="btn btn-primary btn-sm"
                            style={{ width: "100%", justifyContent: "center" }}
                            onClick={() => saveSupplierMapping({
                              po_detail_id: item.po_detail_id,
                              nama_item: item.nama_item,
                              remaining_only: Number(item.qty_terbeli || 0) > 0,
                            })}
                          >
                            {Number(item.qty_terbeli || 0) > 0
                              ? "Simpan supplier sisa & Catat nota"
                              : "Simpan supplier & Catat nota"}
                          </button>
                        </div>
                      )}
                    </>
                  )}
                  {item.status === "alokasi_berlebih" && <div style={{ color: "#b91c1c" }}>Pembelian melebihi rencana</div>}
                </div>
              );
            })}
          </div>

          {purchaseHealth.nilai_belanja_tambahan > 0 && (
            <div style={{ marginBottom: 12, fontSize: 13 }}>
              Pembelian tambahan di luar baris rencana: <strong>{formatRupiah(purchaseHealth.nilai_belanja_tambahan)}</strong>
            </div>
          )}

          <div style={{ display: "flex", flexWrap: "wrap", gap: 8, marginBottom: purchaseHealth.transactions.length || purchaseHealth.invoices.length ? 14 : 0 }}>
            {purchaseHealth.invoices.map(invoice => (
              <Link key={invoice.id} href={`/invoice/${invoice.id}`} className="btn btn-ghost btn-sm">
                Invoice {invoice.nomor_invoice} · {invoice.status} · {formatRupiah(invoice.total)}
                {invoice.sisa_piutang !== null && ` · Sisa ${formatRupiah(invoice.sisa_piutang)}`}
              </Link>
            ))}
          </div>

          {purchaseHealth.transactions.length > 0 ? (
            <div className="table-wrapper">
              <table>
                <thead>
                  <tr>
                    <th>Tanggal / Transaksi</th><th>Supplier</th><th>Item / Qty</th>
                    <th style={{ textAlign: "right" }}>Nilai estimasi / aktual</th>
                    {(isAdmin || canManageSupplierReceipts) && <th style={{ textAlign: "center" }}>Aksi</th>}
                  </tr>
                </thead>
                <tbody>
                  {purchaseHealth.transactions.map(transaction => {
                    const receiptSupplier = supplierReceiptRows.find(
                      supplier => Number(supplier.supplier_id) === Number(transaction.supplier_id)
                    );
                    return (
                    <Fragment key={transaction.id}>
                      <tr>
                        <td>
                          {transaction.estimasi
                            ? transaction.nomor_transaksi
                            : isAdmin
                              ? <Link href={`/belanja/${transaction.id}`}>{transaction.nomor_transaksi}</Link>
                              : transaction.nomor_transaksi}
                          {transaction.estimasi && <span style={{ marginLeft: 6, color: "#b45309", fontSize: 10, fontWeight: 700 }}>ESTIMASI · BELUM DIBELI</span>}
                          <div style={{ color: "var(--color-muted)", fontSize: 11 }}>{formatDate(transaction.tanggal_belanja)}</div>
                        </td>
                        <td>{transaction.supplier_nama || "—"}</td>
                        <td>{transaction.details.map((detail, index) => (
                          <div key={`${detail.nama_item}-${index}`} style={{ fontSize: 12, marginBottom: 3 }}>
                            {detail.nama_item} · {transaction.estimasi
                              ? `${detail.qty_ke_po} ${detail.satuan_po || ""} (estimasi)`
                              : `${detail.qty_beli} ${detail.satuan_nota || ""}`}
                            {detail.tambahan_di_luar_rencana ? " (tambahan)" : ""}
                          </div>
                        ))}</td>
                        <td style={{ textAlign: "right" }} className="rupiah">{formatRupiah(transaction.total_dialokasikan_ke_po)}</td>
                        {(isAdmin || canManageSupplierReceipts) && (
                          <td style={{ textAlign: "center" }}>
                            {transaction.estimasi
                              && canManageSupplierReceipts
                              && receiptSupplier?.has_remaining_qty ? (
                              <button className="btn btn-primary btn-sm" onClick={() => openSupplierReceipt(receiptSupplier)}>
                                Catat nota aktual
                              </button>
                            ) : transaction.estimasi
                              && receiptSupplier
                              && !receiptSupplier.has_remaining_qty ? (
                              <span style={{ color: "var(--color-muted)", fontSize: 12 }}>
                                Sisa PO 0 · nota tidak dapat dicatat ulang
                              </span>
                            ) : !transaction.estimasi ? (
                              <div style={{ display: "inline-flex", gap: 6, flexWrap: "wrap", justifyContent: "center" }}>
                                {canManageSupplierReceipts && receiptSupplier?.has_remaining_qty && (
                                  <button className="btn btn-primary btn-sm" onClick={() => openSupplierReceipt(receiptSupplier)}>
                                    Catat nota sisa
                                  </button>
                                )}
                                {isAdmin && (
                                  <button className="btn btn-ghost btn-sm" onClick={() => openTransactionEdit(transaction.id)}>
                                    ✏️ Edit
                                  </button>
                                )}
                              </div>
                            ) : transaction.estimasi ? (
                              <span style={{ color: "var(--color-muted)", fontSize: 12 }}>
                                {receiptSupplier ? "Tidak ada akses input nota" : "Petakan supplier item di atas"}
                              </span>
                            ) : null}
                          </td>
                        )}
                      </tr>
                      {editingTransaction?.id === transaction.id && (
                        <tr>
                          <td colSpan={isAdmin || canManageSupplierReceipts ? 5 : 4} style={{ background: "#f8fafc", padding: 16 }}>
                            <div style={{ display: "grid", gap: 12 }}>
                              <div style={{ display: "grid", gap: 5, maxWidth: 420 }}>
                                <span className="form-label">Supplier transaksi</span>
                                <SupplierPicker
                                  compact
                                  suppliers={supplierList}
                                  value={editingTransaction.supplier_id}
                                  fallbackName={editingTransaction.supplier_nama}
                                  allowCreate={canManageSupplierReceipts}
                                  placeholder="Pilih atau tambah supplier..."
                                  onChange={(supplierId, supplierObj) => setEditingTransaction(current => ({
                                    ...current,
                                    supplier_id: supplierId ? String(supplierId) : "",
                                    supplier_nama: supplierObj?.nama || current.supplier_nama,
                                  }))}
                                  onSupplierCreated={handleSupplierCreated}
                                />
                              </div>
                              <div>
                                <div className="form-label" style={{ marginBottom: 8 }}>Qty dan harga beli aktual</div>
                                <div style={{ display: "grid", gridTemplateColumns: "minmax(100px, 1fr) minmax(75px, 100px) minmax(85px, 110px)", gap: 8, marginBottom: 6, color: "var(--color-muted)", fontSize: 11 }}>
                                  <span></span><span>Qty</span><span>Harga satuan</span>
                                </div>
                                {editingTransaction.details.map(detail => (
                                  <div key={detail.id} style={{ display: "grid", gridTemplateColumns: "minmax(100px, 1fr) minmax(75px, 100px) minmax(85px, 110px)", alignItems: "center", gap: 8, marginBottom: 8 }}>
                                    <span>{detail.nama_item} · {detail.satuan || ""}</span>
                                    <input className="form-control" type="number" min="0" step="0.001"
                                      aria-label={`Qty ${detail.nama_item}`}
                                      value={detail.qty_beli}
                                      onChange={event => setEditingTransaction(current => ({
                                        ...current,
                                        details: current.details.map(item => item.id === detail.id
                                          ? { ...item, qty_beli: event.target.value }
                                          : item),
                                      }))} />
                                    <input className="form-control" type="number" min="0" step="0.01"
                                      aria-label={`Harga ${detail.nama_item}`}
                                      value={detail.harga_satuan}
                                      onChange={event => setEditingTransaction(current => ({
                                        ...current,
                                        details: current.details.map(item => item.id === detail.id
                                          ? { ...item, harga_satuan: event.target.value }
                                          : item),
                                      }))} />
                                  </div>
                                ))}
                              </div>
                              <label style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 12, cursor: "pointer" }}>
                                <input
                                  type="checkbox"
                                  checked={Boolean(editingTransaction.sync_po_qty)}
                                  onChange={event => setEditingTransaction(current => ({
                                    ...current,
                                    sync_po_qty: event.target.checked,
                                  }))}
                                />
                                <span>Sesuaikan juga Qty PO & invoice (bila belum lunas) mengikuti qty transaksi baru</span>
                              </label>
                              <div style={{ fontSize: 12, color: "var(--color-muted)" }}>
                                Perubahan berlaku untuk seluruh transaksi. Total hutang akan disesuaikan dengan pembayaran yang sudah tercatat; harga baru di bawah jumlah terbayar akan ditolak.
                              </div>
                              <div style={{ display: "flex", gap: 8 }}>
                                <button className="btn btn-primary btn-sm" onClick={handleSaveTransactionEdit} disabled={savingTransaction}>
                                  {savingTransaction ? "Menyimpan..." : "Simpan perubahan"}
                                </button>
                                <button className="btn btn-ghost btn-sm" onClick={() => setEditingTransaction(null)} disabled={savingTransaction}>
                                  Batal
                                </button>
                              </div>
                            </div>
                          </td>
                        </tr>
                      )}
                    </Fragment>
                    );
                  })}
                </tbody>
              </table>
            </div>
          ) : (
            <div style={{ color: "var(--color-muted)", fontSize: 12 }}>Belum ada transaksi belanja aktual yang tercatat untuk PO ini.</div>
          )}
        </section>
      )}

      <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 20, marginBottom: 20 }}>
        <div className="card">
          <div className="card-title" style={{ marginBottom: 16 }}>📋 Info PO</div>
          {[
            ["Nomor PO", po.nomor_po],
            ["Dapur", `${po.dapur?.nama} (${po.dapur?.kode})`],
            ["Tanggal PO", formatDate(po.tanggal_po)],
            ["Tanggal Kirim", formatDate(po.tanggal_kirim) || "-"],
            ["PDF Asli", po.pdf_path || "-"],
          ].map(([k, v]) => (
            <div key={k} style={{ display: "flex", marginBottom: 10, fontSize: 13 }}>
              <span style={{ color: "var(--color-muted)", width: 130, flexShrink: 0 }}>{k}</span>
              <span style={{ fontWeight: 600 }}>{v}</span>
            </div>
          ))}
          {po.catatan && (
            <div style={{ marginTop: 8, padding: 10, background: "#f8fafc", borderRadius: 8, fontSize: 13 }}>
              <strong>Catatan:</strong> {po.catatan}
            </div>
          )}
        </div>

        <div className="card">
          <div className="card-title" style={{ marginBottom: 16 }}>💰 Ringkasan Nilai</div>
          {isAdmin && (
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "12px 0", borderBottom: "1px solid var(--color-border)" }}>
              <span style={{ color: "var(--color-muted)", fontSize: 13 }}>Total Estimasi Belanja (Rencana)</span>
              <span style={{ fontWeight: 700, fontSize: 18 }} className="rupiah">{formatRupiah(totalHargaBeli)}</span>
            </div>
          )}
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "12px 0", borderBottom: isAdmin ? "1px solid var(--color-border)" : "none" }}>
            <span style={{ color: "var(--color-muted)", fontSize: 13 }}>
              {isAdmin ? "Total Harga Jual" : "Total Harga"}
            </span>
            <span style={{ fontWeight: 700, fontSize: 18, color: "var(--color-success)" }} className="rupiah">
              {formatRupiah(totalHargaJual)}
            </span>
          </div>
          {isAdmin && (
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "12px 0" }}>
              <span style={{ color: "var(--color-muted)", fontSize: 13 }}>Estimasi Keuntungan</span>
              <span style={{ fontWeight: 700, fontSize: 18, color: "var(--color-primary)" }} className="rupiah">
                {formatRupiah(estimasiKeuntungan)}
              </span>
            </div>
          )}
        </div>
      </div>

      {/* Detail Items */}
      <div className="card">
        <div className="card-header" style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
          <div className="card-title">📦 Item PO ({po.details?.length || 0} item)</div>
          {canEditItems && (
            <button className="btn btn-primary btn-sm" onClick={() => { setShowAddItemModal(true); setError(""); }}>
              + Tambah Item
            </button>
          )}
        </div>
        <div className="table-wrapper">
          <table>
            <thead>
              <tr>
                <th>No</th>
                <th>Nama Item</th>
                <th>Master Item</th>
                <th style={{ textAlign: "right" }}>Qty PO</th>
                <th>Satuan</th>
                {isAdmin ? (
                  <>
                    <th style={{ textAlign: "right" }}>Harga Beli Rencana</th>
                    <th style={{ textAlign: "right" }}>Subtotal Rencana</th>
                    <th style={{ textAlign: "right" }}>Harga Jual</th>
                    <th style={{ textAlign: "right" }}>Subtotal Jual</th>
                  </>
                ) : (
                  <>
                    <th style={{ textAlign: "right" }}>Harga</th>
                    <th style={{ textAlign: "right" }}>Subtotal</th>
                  </>
                )}
                {isAdmin && <th>Terbeli</th>}
                {canEditItems && <th style={{ textAlign: "center" }}>Aksi</th>}
              </tr>
            </thead>
            <tbody>
              {po.details?.map((d, i) => (
                <PORow
                  key={d.id} d={d} i={i} isAdmin={isAdmin} canEditItems={canEditItems} isDraft={isDraft}
                  belanjaStatusItem={belanjaStatus[d.id]}
                  itemCount={po.details.length} reorderingItems={reorderingItems}
                  isEditing={editingId === d.id} editNamaItem={editNamaItem} editQty={editQty} editSatuan={editSatuan} editHarga={editHarga} editHargaJual={editHargaJual}
                  setEditNamaItem={setEditNamaItem} setEditQty={setEditQty} setEditSatuan={setEditSatuan} setEditHarga={setEditHarga} setEditHargaJual={setEditHargaJual}
                  onSaveEdit={handleSaveEdit} onCancelEdit={cancelEdit} onStartEdit={startEdit} onDeleteItem={handleDeleteItem} onMoveItem={handleMoveItem}
                />
              ))}
            </tbody>
            <tfoot>
              <tr style={{ background: "var(--color-bg-alt, #f8fafc)", fontWeight: 700 }}>
                <td colSpan={5} style={{ textAlign: "right", paddingTop: 12 }}>TOTAL:</td>
                {isAdmin ? (
                  <>
                    <td style={{ textAlign: "right", paddingTop: 12 }}>-</td>
                    <td style={{ textAlign: "right", fontWeight: 800, fontSize: 14, paddingTop: 12 }} className="rupiah">
                      {formatRupiah(totalHargaBeli)}
                    </td>
                    <td style={{ textAlign: "right", paddingTop: 12 }}>-</td>
                    <td style={{ textAlign: "right", fontWeight: 800, fontSize: 14, color: "var(--color-success)", paddingTop: 12 }} className="rupiah">
                      {formatRupiah(totalHargaJual)}
                    </td>
                  </>
                ) : (
                  <>
                    <td style={{ textAlign: "right", paddingTop: 12 }}>-</td>
                    <td style={{ textAlign: "right", fontWeight: 800, fontSize: 14, color: "var(--color-success)", paddingTop: 12 }} className="rupiah">
                      {formatRupiah(totalHargaJual)}
                    </td>
                  </>
                )}
                {isAdmin && <td></td>}
                {canEditItems && <td></td>}
              </tr>
            </tfoot>
          </table>
        </div>
      </div>

      {/* Modal Tambah Item */}
      {showAddItemModal && (
        <div className="modal-overlay" onClick={() => setShowAddItemModal(false)}>
          <div className="modal" onClick={e => e.stopPropagation()} style={{ maxWidth: 560 }}>
            <div className="modal-header">
              <div className="modal-title">+ Tambah Item ke PO</div>
              <button className="btn btn-ghost btn-sm" onClick={() => setShowAddItemModal(false)}>✕</button>
            </div>
            <div className="modal-body">
              {/* Tab */}
              <div style={{ display: "flex", gap: 8, marginBottom: 16 }}>
                <button className={`btn ${addMode === "catalog" ? "btn-primary" : "btn-ghost"} btn-sm`}
                  onClick={() => setAddMode("catalog")}>📋 Dari Katalog</button>
                <button className={`btn ${addMode === "manual" ? "btn-primary" : "btn-ghost"} btn-sm`}
                  onClick={() => setAddMode("manual")}>✏️ Item Manual</button>
              </div>

              {addMode === "catalog" ? (
                <div>
                  <input className="form-control" placeholder="🔍 Cari item..." style={{ marginBottom: 10 }}
                    value={addSearch} onChange={e => setAddSearch(e.target.value)} />
                  <div style={{ maxHeight: 240, overflowY: "auto", border: "1px solid var(--color-border)", borderRadius: 8 }}>
                    {filteredCatalog.slice(0, 30).map(h => (
                      <div key={h.id} onClick={() => setAddCatalogItem(h)}
                        style={{
                          padding: "8px 12px", cursor: "pointer", fontSize: 13,
                          background: addCatalogItem?.id === h.id ? "rgba(99,102,241,0.1)" : "transparent",
                          borderBottom: "1px solid var(--color-border)",
                          display: "flex", justifyContent: "space-between", alignItems: "center"
                        }}>
                        <div>
                          <div style={{ fontWeight: 600 }}>{h.item.nama_item}</div>
                          <div style={{ color: "var(--color-muted)", fontSize: 11 }}>{h.item.satuan} · {h.item.kategori}</div>
                        </div>
                        <div style={{ fontWeight: 700, color: "var(--color-primary)" }}>{formatRupiah(getDisplayPrice(h))}</div>
                      </div>
                    ))}
                    {filteredCatalog.length === 0 && (
                      <div style={{ padding: 20, textAlign: "center", color: "var(--color-muted)" }}>Item tidak ditemukan</div>
                    )}
                  </div>
                  {addCatalogItem && (
                    <div style={{ marginTop: 12, padding: "10px 12px", background: "rgba(99,102,241,0.06)", borderRadius: 8, display: "grid", gap: 8 }}>
                      <div style={{ fontSize: 13, fontWeight: 600 }}>
                        {addCatalogItem.item.nama_item} — {formatRupiah(getDisplayPrice(addCatalogItem))}/{addCatalogItem.item.satuan}
                      </div>
                      <input className="form-control" type="number" min="0.01" step="0.01"
                        placeholder={`Qty (${addCatalogItem.item.satuan})`}
                        value={addQty} onChange={e => setAddQty(e.target.value)} />
                      {canManageSupplierReceipts && (
                        <div>
                          <label className="form-label" style={{ fontSize: 11, marginBottom: 4 }}>Supplier (Opsional)</label>
                          <SupplierPicker
                            compact
                            suppliers={supplierList}
                            value={addSupplierId}
                            fallbackName={addSupplierName}
                            allowCreate={canManageSupplierReceipts}
                            placeholder="Pilih atau tambah supplier baru..."
                            onChange={(supplierId, supplierObj) => {
                              setAddSupplierId(supplierId);
                              setAddSupplierName(supplierObj?.nama || "");
                            }}
                            onSupplierCreated={handleSupplierCreated}
                          />
                        </div>
                      )}
                    </div>
                  )}
                </div>
              ) : (
                <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                  <input className="form-control" placeholder="Nama Item *"
                    value={addManual.nama_item} onChange={e => setAddManual({ ...addManual, nama_item: e.target.value })} />
                  <div style={{ display: "flex", gap: 10 }}>
                    <input type="number" className="form-control" placeholder="Qty *" style={{ flex: 1 }}
                      value={addManual.qty} onChange={e => setAddManual({ ...addManual, qty: e.target.value })} />
                    <input className="form-control" placeholder="Satuan" style={{ flex: 1 }}
                      value={addManual.satuan} onChange={e => setAddManual({ ...addManual, satuan: e.target.value })} />
                  </div>
                  <div style={{ display: "grid", gridTemplateColumns: isAdmin ? "1fr 1fr" : "1fr", gap: 12 }}>
                    <div>
                      <label className="form-label" style={{ fontSize: 12 }}>Harga Beli Rencana (Rp) *</label>
                      <input className="form-control" type="number" min="0" step="1" placeholder="Rp"
                        value={addManual.harga_satuan} onChange={e => setAddManual({ ...addManual, harga_satuan: e.target.value })} />
                    </div>
                    {isAdmin && (
                      <div>
                        <label className="form-label" style={{ fontSize: 12 }}>Harga Jual (Rp) *</label>
                        <input className="form-control" type="number" min="0" step="1" placeholder="Rp"
                          value={addManual.harga_jual} onChange={e => setAddManual({ ...addManual, harga_jual: e.target.value })} />
                      </div>
                    )}
                  </div>
                  {!isAdmin && addManual.harga_satuan > 0 && (
                    <div style={{ fontSize: 11, color: "var(--color-muted)", padding: "6px 8px", background: "#f8fafc", borderRadius: 6 }}>
                      💡 Harga Jual akan dihitung otomatis oleh sistem dari katalog atau margin yang berlaku.
                    </div>
                  )}
                  {canManageSupplierReceipts && (
                    <div>
                      <label className="form-label" style={{ fontSize: 11, marginBottom: 4 }}>Supplier (Opsional)</label>
                      <SupplierPicker
                        compact
                        suppliers={supplierList}
                        value={addManual.supplier_id}
                        fallbackName={addManual.supplier_name}
                        allowCreate={canManageSupplierReceipts}
                        placeholder="Pilih atau tambah supplier baru..."
                        onChange={(supplierId, supplierObj) => setAddManual(prev => ({
                          ...prev,
                          supplier_id: supplierId,
                          supplier_name: supplierObj?.nama || "",
                        }))}
                        onSupplierCreated={handleSupplierCreated}
                      />
                    </div>
                  )}
                  <div style={{ fontSize: 11, color: "var(--color-muted)", marginTop: 8 }}>*Item manual akan otomatis ditambahkan ke Master Item.</div>
                </div>
              )}
            </div>
            <div className="modal-footer">
              <button className="btn btn-ghost" onClick={() => setShowAddItemModal(false)}>Batal</button>
              <button className="btn btn-primary" disabled={addSaving}
                onClick={addMode === "catalog" ? handleAddFromCatalog : handleAddManual}>
                {addSaving ? <span className="spinner"></span> : "+ Tambah ke PO"}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Invoice Modal */}
      {showInvoiceModal && (
        <div className="modal-overlay" onClick={() => setShowInvoiceModal(false)}>
          <div className="modal" onClick={e => e.stopPropagation()}>
            <div className="modal-header">
              <div className="modal-title">🧾 Generate Invoice</div>
              <button className="btn btn-ghost btn-sm" onClick={() => setShowInvoiceModal(false)}>✕</button>
            </div>
            <div className="modal-body">
              <div className="form-group">
                <label className="form-label">Tanggal Invoice *</label>
                <input className="form-control" type="date" value={invoiceForm.tanggal_invoice}
                  onChange={e => setInvoiceForm({ ...invoiceForm, tanggal_invoice: e.target.value })} />
              </div>
              <div className="form-group">
                <label className="form-label">Jatuh Tempo (kosong = +14 hari)</label>
                <input className="form-control" type="date" value={invoiceForm.jatuh_tempo}
                  onChange={e => setInvoiceForm({ ...invoiceForm, jatuh_tempo: e.target.value })} />
              </div>
              <div className="form-group">
                <label className="form-label">Catatan</label>
                <textarea className="form-control" rows={3} value={invoiceForm.catatan}
                  onChange={e => setInvoiceForm({ ...invoiceForm, catatan: e.target.value })} />
              </div>
              <div className="alert alert-info">
                💡 Harga jual pada invoice menggunakan harga jual yang ada di kolom tabel Draft PO.
              </div>
            </div>
            <div className="modal-footer">
              <button className="btn btn-ghost" onClick={() => setShowInvoiceModal(false)}>Batal</button>
              <button className="btn btn-warning" onClick={handleGenerateInvoice} disabled={actionLoading}>
                {actionLoading ? <span className="spinner"></span> : "🧾 Generate Invoice"}
              </button>
            </div>
          </div>
        </div>
      )}

      {priceImpacts.length > 0 && (
        <div className="modal-overlay" onClick={() => setPriceImpacts([])}>
          <div className="modal" onClick={event => event.stopPropagation()} style={{ maxWidth: 850 }}>
            <div className="modal-header">
              <div className="modal-title">⚠️ Harga berubah setelah nota</div>
              <button className="btn btn-ghost btn-sm" onClick={() => setPriceImpacts([])}>✕</button>
            </div>
            <div className="modal-body">
              <p style={{ marginTop: 0, color: "var(--color-muted)", fontSize: 13 }}>
                Perubahan ini hanya memperbarui estimasi harga beli PO jika Anda memilih PO. Harga jual tidak pernah diubah otomatis.
              </p>
              {priceImpacts.map((impact, index) => (
                <div key={`${impact.item_id}-${impact.supplier_id}`} style={{ borderTop: "1px solid var(--color-border)", paddingTop: 12, marginTop: 12 }}>
                  <strong>{impact.nama_item}</strong>
                  <span style={{ marginLeft: 8, fontSize: 12, color: "var(--color-muted)" }}>
                    {impact.supplier_nama} · {impact.sumber_nota || "Nota"}
                  </span>
                  <div style={{ marginTop: 5, fontSize: 13 }}>
                    {formatRupiah(impact.harga_lama)} → <strong>{formatRupiah(impact.harga_baru)}</strong>
                    {" "}({impact.selisih_persen === null ? "—" : `${impact.selisih_persen}%`})
                  </div>
                  {impact.po_terdampak?.length > 0 ? (
                    <div style={{ marginTop: 8, display: "grid", gap: 7 }}>
                      {impact.po_terdampak.map(target => (
                        <label key={`${index}-${target.po_id}`} style={{ display: "flex", gap: 8, alignItems: "flex-start", padding: 8, background: "var(--color-bg)", borderRadius: 6 }}>
                          <input type="checkbox" checked={selectedImpactPOs.includes(target.po_id)}
                            onChange={event => setSelectedImpactPOs(current => event.target.checked
                              ? [...new Set([...current, target.po_id])]
                              : current.filter(poId => poId !== target.po_id))} />
                          <span>
                            <strong>{target.nomor_po}</strong> · {target.tanggal_po} · {target.dapur || "Dapur"}
                            {target.details.map(detail => (
                              <span key={detail.po_detail_id} style={{ display: "block", fontSize: 12, color: "var(--color-muted)" }}>
                                {detail.nama_item}: {detail.qty} · {formatRupiah(detail.harga_lama)} → {formatRupiah(detail.harga_baru)}
                              </span>
                            ))}
                          </span>
                        </label>
                      ))}
                    </div>
                  ) : (
                    <div style={{ marginTop: 6, color: "var(--color-muted)", fontSize: 12 }}>Tidak ada PO berikutnya yang memenuhi syarat pembaruan.</div>
                  )}
                </div>
              ))}
              {Object.entries(marginWarningsByPO).map(([targetPOId, warnings]) => (
                <div key={`margin-${targetPOId}`} className="alert alert-warning" style={{ display: "block", marginTop: 12 }}>
                  <strong>Margin di bawah batas minimum {warnings[0].margin_min_persen}%</strong>
                  {warnings.map((warning, index) => (
                    <div key={`${warning.po_detail_id}-${index}`} style={{ fontSize: 12, marginTop: 4 }}>
                      {warning.nama_item}: margin {warning.margin_persen}% (harga jual {formatRupiah(warning.harga_jual)}, harga beli baru {formatRupiah(warning.harga_beli_baru)})
                    </div>
                  ))}
                  {isAdmin && (
                    <button className="btn btn-ghost btn-sm" style={{ marginTop: 8 }}
                      onClick={() => handleSyncImpactedSalesPrice(
                        Number(targetPOId),
                        [...new Set(warnings.map(warning => warning.item_id).filter(Boolean))]
                      )}>
                      Sinkronkan harga jual dari Master Harga secara manual
                    </button>
                  )}
                </div>
              ))}
            </div>
            <div className="modal-footer">
              <button className="btn btn-ghost" onClick={() => {
                setPriceImpacts([]);
                setSelectedImpactPOs([]);
              }}>Biarkan harga PO</button>
              {isAdmin && (
                <button className="btn btn-primary" disabled={!selectedImpactPOs.length || applyingPriceImpacts}
                  onClick={handleApplyPriceImpacts}>
                  {applyingPriceImpacts ? <span className="spinner"></span> : `Perbarui harga beli (${selectedImpactPOs.length} PO)`}
                </button>
              )}
            </div>
          </div>
        </div>
      )}

      {/* SJ Modal */}
      {showSJModal && (
        <div className="modal-overlay" onClick={() => setShowSJModal(false)}>
          <div className="modal" onClick={e => e.stopPropagation()}>
            <div className="modal-header">
              <div className="modal-title">🚚 Buat Surat Jalan</div>
              <button className="btn btn-ghost btn-sm" onClick={() => setShowSJModal(false)}>✕</button>
            </div>
            <div className="modal-body">
              <div className="form-group">
                <label className="form-label">Tanggal Kirim *</label>
                <input className="form-control" type="date" value={sjForm.tanggal_kirim}
                  onChange={e => setSJForm({ ...sjForm, tanggal_kirim: e.target.value })} />
              </div>
              <div className="form-grid">
                <div className="form-group">
                  <label className="form-label">Pengirim</label>
                  <input className="form-control" placeholder="Nama pengirim" value={sjForm.pengirim}
                    onChange={e => setSJForm({ ...sjForm, pengirim: e.target.value })} />
                </div>
                <div className="form-group">
                  <label className="form-label">Penerima</label>
                  <input className="form-control" placeholder="Nama penerima" value={sjForm.penerima}
                    onChange={e => setSJForm({ ...sjForm, penerima: e.target.value })} />
                </div>
              </div>
            </div>
            <div className="modal-footer">
              <button className="btn btn-ghost" onClick={() => setShowSJModal(false)}>Batal</button>
              <button className="btn btn-primary" onClick={handleGenerateSJ} disabled={actionLoading}>
                {actionLoading ? <span className="spinner"></span> : "🚚 Buat Surat Jalan"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

const PORow = memo(function PORow({ 
  d, i, isAdmin, canEditItems, isDraft, belanjaStatusItem, itemCount, reorderingItems,
  isEditing, editNamaItem, editQty, editSatuan, editHarga, editHargaJual,
  setEditNamaItem, setEditQty, setEditSatuan, setEditHarga, setEditHargaJual,
  onSaveEdit, onCancelEdit, onStartEdit, onDeleteItem, onMoveItem
}) {
  const qty = isEditing ? (parseFloat(editQty) || 0) : Number(d.qty || 0);
  const hbeli = isEditing ? (parseFloat(editHarga) || 0) : Number(d.harga_satuan || 0);
  const hjual = isEditing
    ? (parseFloat(editHargaJual) || 0)
    : Number(d.harga_jual ?? d.harga_satuan ?? 0);
  const subtotalBeli = qty * hbeli;
  const subtotalJual = qty * hjual;

  return (
    <tr className={isEditing ? "item-row-editing" : ""}>
      <td>{i + 1}</td>
      <td>
        {isEditing ? (
          <input className="edit-input" type="text" style={{ width: 150 }}
            value={editNamaItem} onChange={e => setEditNamaItem(e.target.value)} aria-label="Nama item" />
        ) : <strong>{d.nama_item_raw || d.item?.nama_item}</strong>}
      </td>
      <td>
        {d.item ? (
          <span style={{ color: "var(--color-success)", fontSize: 12 }}>✓ {d.item.nama_item}</span>
        ) : (
          <span className="badge badge-warning">Belum dimap</span>
        )}
      </td>
      <td style={{ textAlign: "right" }}>
        {isEditing ? (
          <input className="edit-input" type="number" min="0.01" step="0.01"
            value={editQty} onChange={e => setEditQty(e.target.value)} />
        ) : d.qty}
      </td>
      <td>
        {isEditing ? (
          <input className="edit-input" type="text" style={{ width: 70 }}
            value={editSatuan} onChange={e => setEditSatuan(e.target.value)} placeholder="Satuan" />
        ) : (d.satuan || "-")}
      </td>
      {isAdmin ? (
        <>
          <td style={{ textAlign: "right" }} className="rupiah">
            {isEditing ? (
              <input className="edit-input" type="number" min="0" step="1"
                value={editHarga} onChange={e => setEditHarga(e.target.value)} />
            ) : formatRupiah(d.harga_satuan)}
          </td>
          <td style={{ textAlign: "right" }} className="rupiah">
            {formatRupiah(isNaN(subtotalBeli) ? 0 : subtotalBeli)}
          </td>
          <td style={{ textAlign: "right", color: "var(--color-success)" }} className="rupiah">
            {isEditing ? (
              isAdmin ? (
                <input className="edit-input" type="number" min="0" step="1"
                  value={editHargaJual} onChange={e => setEditHargaJual(e.target.value)} />
              ) : (
                <span title="Harga jual tidak dapat diubah oleh akuntan">{formatRupiah(isNaN(hjual) ? 0 : hjual)} 🔒</span>
              )
            ) : formatRupiah(isNaN(hjual) ? 0 : hjual)}
          </td>
          <td style={{ textAlign: "right", color: "var(--color-success)" }} className="rupiah">
            {formatRupiah(isNaN(subtotalJual) ? 0 : subtotalJual)}
          </td>
        </>
      ) : (
        <>
          <td style={{ textAlign: "right", color: "var(--color-success)" }} className="rupiah">
            {formatRupiah(isNaN(hjual) ? 0 : hjual)}
          </td>
          <td style={{ textAlign: "right", color: "var(--color-success)" }} className="rupiah">
            {formatRupiah(isNaN(subtotalJual) ? 0 : subtotalJual)}
          </td>
        </>
      )}
      {isAdmin && (
        <td style={{ minWidth: 100 }}>
          {(() => {
            const bs = belanjaStatusItem;
            if (!bs) return <span style={{ fontSize: 11, color: "#94a3b8" }}>—</span>;
            const pct = Math.min(bs.persen_terbeli, 100);
            const color = pct >= 100 ? "#22c55e" : pct > 0 ? "#f59e0b" : "#e2e8f0";
            return (
              <div style={{ minWidth: 90 }}>
                <div style={{ height: 6, background: "#e2e8f0", borderRadius: 99, overflow: "hidden", marginBottom: 2 }}>
                  <div style={{ height: "100%", width: `${pct}%`, background: color, borderRadius: 99, transition: "width 0.3s" }} />
                </div>
                <div style={{ fontSize: 10, color: pct >= 100 ? "#059669" : "#92400e" }}>
                  {bs.qty_terbeli}/{bs.qty_po} {d.satuan}
                </div>
              </div>
            );
          })()}
        </td>
      )}
      {canEditItems && (
        <td style={{ textAlign: "center" }}>
          {isEditing ? (
            <div style={{ display: "flex", gap: 4, justifyContent: "center" }}>
              <button className="btn btn-success btn-sm" style={{ padding: "3px 10px", fontSize: 12 }}
                onClick={() => onSaveEdit(d.id)}>✓ Simpan</button>
              <button className="btn btn-ghost btn-sm" style={{ padding: "3px 8px", fontSize: 12 }}
                onClick={onCancelEdit}>✕</button>
            </div>
          ) : (
            <div style={{ display: "flex", gap: 4, justifyContent: "center" }}>
              <button className="btn btn-ghost btn-sm" style={{ padding: "3px 6px", fontSize: 12 }}
                disabled={reorderingItems || i === 0} onClick={() => onMoveItem(i, -1)} title="Naikkan urutan">↑</button>
              <button className="btn btn-ghost btn-sm" style={{ padding: "3px 6px", fontSize: 12 }}
                disabled={reorderingItems || i === itemCount - 1} onClick={() => onMoveItem(i, 1)} title="Turunkan urutan">↓</button>
              <button className="btn btn-ghost btn-sm" style={{ padding: "3px 8px", fontSize: 12 }}
                onClick={() => onStartEdit(d)}>✏️ Edit</button>
              {isDraft && (
                <button className="btn btn-ghost btn-sm" style={{ color: "#dc2626", padding: "3px 8px", fontSize: 12 }}
                  onClick={() => onDeleteItem(d.id)}>🗑</button>
              )}
            </div>
          )}
        </td>
      )}
    </tr>
  );
}, (prev, next) => {
  if (prev.isEditing !== next.isEditing) return false;
  if (next.isEditing) return false;
  return prev.d === next.d && prev.belanjaStatusItem === next.belanjaStatusItem;
});

PODetail.title = "Detail PO";
