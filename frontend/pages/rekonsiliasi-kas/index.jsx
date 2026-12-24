import { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { rekonsiliasiKasApi, supplierApi } from "@/lib/api";
import { formatRupiah } from "@/components/Layout";
import WeekRangePicker from "@/components/WeekRangePicker";
import { getLocalDateString, getSundaySaturdayRange } from "@/lib/weekRange";

function formatDate(value) {
  if (!value) return "—";
  return new Date(`${value}T00:00`).toLocaleDateString("id-ID", {
    day: "2-digit",
    month: "short",
    year: "numeric",
  });
}

function formatDateTime(value) {
  if (!value) return "—";
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return value;
  return parsed.toLocaleString("id-ID", {
    day: "2-digit",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

const auditActionLabels = {
  match_blj: "Pencocokan BLJ",
  match_po: "Pencocokan PO",
  match_invoice: "Pencocokan invoice",
  match_invoice_items: "Pencocokan item invoice",
  unmatch: "Pembatalan pencocokan",
  classify_non_purchase: "Klasifikasi non-pembelian",
  clear_non_purchase: "Penghapusan klasifikasi",
  mark_duplicate: "Penandaan mutasi duplikat",
};

const auditSourceLabels = {
  manual: "Manual",
  automatic: "Otomatis",
  import: "Impor",
};

function toCents(value) {
  return Math.round(Number(value) * 100);
}

function sumCents(values) {
  return values.reduce((total, value) => total + toCents(value), 0);
}

function formatSelisihTransfer(jumlahTransfer, totalTransaksi) {
  const differenceCents = toCents(jumlahTransfer) - toCents(totalTransaksi);
  if (!differenceCents) return "Nominal pas";
  return `${differenceCents > 0 ? "Kelebihan transfer" : "Kekurangan transfer"} ${formatRupiah(Math.abs(differenceCents) / 100)}`;
}

export default function RekonsiliasiKasPage() {
  const [mutasis, setMutasis] = useState([]);
  const [dailySummary, setDailySummary] = useState([]);
  const [unmatchedTransactions, setUnmatchedTransactions] = useState([]);
  const [unmatchedLoading, setUnmatchedLoading] = useState(true);
  const [transferMonth, setTransferMonth] = useState(() => getLocalDateString().slice(0, 7));
  const [pendingTransfers, setPendingTransfers] = useState([]);
  const [pendingTransferTotal, setPendingTransferTotal] = useState(0);
  const [pendingTransferCount, setPendingTransferCount] = useState(0);
  const [pendingTransferLoading, setPendingTransferLoading] = useState(true);
  const [loading, setLoading] = useState(true);
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [importWarnings, setImportWarnings] = useState([]);
  const [showAliasManager, setShowAliasManager] = useState(false);
  const [supplierAliases, setSupplierAliases] = useState([]);
  const [activeSuppliers, setActiveSuppliers] = useState([]);
  const [aliasForm, setAliasForm] = useState({ alias: "", supplier_id: "" });
  const [showClassificationRules, setShowClassificationRules] = useState(false);
  const [classificationCategories, setClassificationCategories] = useState([]);
  const [classificationRules, setClassificationRules] = useState([]);
  const [classificationRuleForm, setClassificationRuleForm] = useState({ keyword: "", kategori: "" });
  const [classificationDraft, setClassificationDraft] = useState({});
  const [selectedNonPurchase, setSelectedNonPurchase] = useState([]);
  const [bulkClassification, setBulkClassification] = useState({ kategori: "", catatan: "" });
  const [auditEntries, setAuditEntries] = useState({});
  const [auditLoading, setAuditLoading] = useState({});
  const [visibleAudit, setVisibleAudit] = useState({});
  const [filter, setFilter] = useState({ status: "" });
  const [searchText, setSearchText] = useState("");
  const [flowFilter, setFlowFilter] = useState("");
  const [amountFilter, setAmountFilter] = useState({ min: "", max: "" });
  const [customPeriod, setCustomPeriod] = useState({ start: "", end: "" });
  const [weekDate, setWeekDate] = useState("");
  const [selected, setSelected] = useState({});
  const [selectedAllocations, setSelectedAllocations] = useState({});
  const [selectedPOs, setSelectedPOs] = useState({});
  const [selectedInvoices, setSelectedInvoices] = useState({});
  const [candidateSearch, setCandidateSearch] = useState({});
  const [searchedCandidates, setSearchedCandidates] = useState({});
  const [suggestions, setSuggestions] = useState({});
  const [suggestionLoading, setSuggestionLoading] = useState({});
  const [selectedInvoiceSuggestion, setSelectedInvoiceSuggestion] = useState({});
  const period = useMemo(() => {
    const weekPeriod = getSundaySaturdayRange(weekDate);
    if (!weekPeriod) return null;
    return {
      start: customPeriod.start || weekPeriod.start,
      end: customPeriod.end || weekPeriod.end,
    };
  }, [weekDate, customPeriod]);
  const invalidDateRange = Boolean(period && period.start > period.end);
  const invalidAmountRange = Boolean(
    amountFilter.min !== ""
    && amountFilter.max !== ""
    && Number(amountFilter.min) > Number(amountFilter.max)
  );
  const visibleMutasis = useMemo(() => {
    const terms = searchText.trim().toLocaleLowerCase("id").split(/\s+/).filter(Boolean);
    const minAmount = amountFilter.min === "" ? null : Number(amountFilter.min);
    const maxAmount = amountFilter.max === "" ? null : Number(amountFilter.max);
    if (invalidDateRange || invalidAmountRange) return [];
    return mutasis.filter(mutasi => {
      const amount = Number(mutasi.jumlah);
      if (flowFilter && mutasi.jenis !== flowFilter) return false;
      if (minAmount != null && amount < minAmount) return false;
      if (maxAmount != null && amount > maxAmount) return false;
      if (!terms.length) return true;
      const transactions = mutasi.transaksi_belanja_list
        || (mutasi.transaksi_belanja ? [mutasi.transaksi_belanja] : []);
      const searchValues = [
        mutasi.id,
        mutasi.tanggal,
        mutasi.deskripsi,
        mutasi.sumber_sheet,
        mutasi.status_final_label,
        mutasi.jumlah,
        formatRupiah(mutasi.jumlah),
        ...transactions.flatMap(transaction => [
          transaction.id,
          transaction.nomor_transaksi,
          transaction.tanggal_belanja,
          transaction.supplier_nama,
          transaction.total,
          formatRupiah(transaction.total),
        ]),
        ...(mutasi.po_list || []).flatMap(po => [
          po.nomor_po,
          po.supplier_nama,
          po.dapur,
          po.total_estimasi,
          formatRupiah(po.total_estimasi),
        ]),
        ...(mutasi.invoice_item_matches || []).flatMap(item => [
          item.invoice,
          item.nama_item,
          item.supplier_sumber,
        ]),
      ];
      const searchableText = searchValues.filter(value => value != null)
        .join(" ")
        .toLocaleLowerCase("id");
      return terms.every(term => searchableText.includes(term));
    });
  }, [
    amountFilter,
    flowFilter,
    invalidAmountRange,
    invalidDateRange,
    mutasis,
    searchText,
  ]);
  const weeklyTotals = useMemo(() => dailySummary.reduce((totals, day) => ({
    debit: totals.debit + Number(day.debit || 0),
    kredit: totals.kredit + Number(day.kredit || 0),
    jumlahDebit: totals.jumlahDebit + Number(day.jumlah_debit || 0),
    jumlahBelumCocok: totals.jumlahBelumCocok + Number(day.jumlah_belum_cocok || 0),
    nominalBelumCocok: totals.nominalBelumCocok + Number(day.debit_belum_cocok || 0),
    jumlahNonPembelian: totals.jumlahNonPembelian + Number(day.jumlah_non_pembelian || 0),
    nominalNonPembelian: totals.nominalNonPembelian + Number(day.debit_non_pembelian || 0),
  }), {
    debit: 0,
    kredit: 0,
    jumlahDebit: 0,
    jumlahBelumCocok: 0,
    nominalBelumCocok: 0,
    jumlahNonPembelian: 0,
    nominalNonPembelian: 0,
  }), [dailySummary]);
  const jumlahCocok = Math.max(
    weeklyTotals.jumlahDebit
    - weeklyTotals.jumlahBelumCocok
    - weeklyTotals.jumlahNonPembelian,
    0,
  );
  const jumlahSisaBLJ = unmatchedTransactions.length;
  const nominalSisaBLJ = unmatchedTransactions.reduce(
    (total, transaction) => total + Number(transaction.sisa_belum_dibayar || 0),
    0,
  );
  const handleWeekChange = (value) => {
    setLoading(true);
    setCustomPeriod({ start: "", end: "" });
    setWeekDate(value);
  };

  const handleCustomPeriodChange = (key, value) => {
    const nextPeriod = { ...customPeriod, [key]: value };
    const weekPeriod = getSundaySaturdayRange(weekDate);
    const start = nextPeriod.start || weekPeriod?.start;
    const end = nextPeriod.end || weekPeriod?.end;
    const isValid = !start || !end || start <= end;
    setLoading(isValid);
    setUnmatchedLoading(isValid);
    setCustomPeriod(nextPeriod);
  };

  const handleStatusFilterChange = (status) => {
    setLoading(true);
    setUnmatchedLoading(true);
    setFilter({ status });
  };

  const handleResetFilters = () => {
    if (filter.status || customPeriod.start || customPeriod.end) {
      setLoading(true);
      setUnmatchedLoading(true);
    }
    setFilter({ status: "" });
    setSearchText("");
    setFlowFilter("");
    setAmountFilter({ min: "", max: "" });
    setCustomPeriod({ start: "", end: "" });
  };

  const load = useCallback(async () => {
    if (!period) return;
    if (period.start > period.end) return;
    setLoading(true);
    try {
      const params = {};
      if (filter.status) params.status = filter.status;
      params.tanggal_mulai = period.start;
      params.tanggal_selesai = period.end;
      const [response, summaryResponse] = await Promise.all([
        rekonsiliasiKasApi.list(params),
        rekonsiliasiKasApi.dailySummary({
          tanggal_mulai: period.start,
          tanggal_selesai: period.end,
        }),
      ]);
      setMutasis(response.data);
      setDailySummary(summaryResponse.data);
      setSelected(Object.fromEntries(
        response.data
          .filter(item => !item.transaksi_belanja && item.kandidat?.length)
          .map(item => [item.id, []])
      ));
      setSelectedAllocations(Object.fromEntries(
        response.data
          .filter(item => !item.transaksi_belanja && item.kandidat?.length)
          .map(item => [item.id, {}])
      ));
      setSelectedPOs(Object.fromEntries(
        response.data
          .filter(item => !item.transaksi_belanja && item.po_kandidat?.length)
          .map(item => [item.id, []])
      ));
      setSelectedInvoices(Object.fromEntries(
        response.data.map(item => [item.id, []])
      ));
      setSelectedInvoices(Object.fromEntries(
        response.data
          .map(item => [item.id, []])
      ));
      setUnmatchedLoading(true);
      rekonsiliasiKasApi.unmatchedTransactions({
        tanggal_mulai: period.start,
        tanggal_selesai: period.end,
      })
        .then(unmatchedResponse => setUnmatchedTransactions(unmatchedResponse.data))
        .catch(e => setError(e.response?.data?.detail || "Gagal memuat sisa transaksi belanja."))
        .finally(() => setUnmatchedLoading(false));
    } catch (e) {
      setError(e.response?.data?.detail || "Gagal memuat mutasi kas.");
    } finally {
      setLoading(false);
    }
  }, [filter, period]);

  useEffect(() => {
    Promise.resolve().then(() => setWeekDate(getLocalDateString()));
  }, []);

  useEffect(() => {
    if (!period) return undefined;
    if (period.start > period.end) return undefined;
    let active = true;
    const params = {};
    if (filter.status) params.status = filter.status;
    params.tanggal_mulai = period.start;
    params.tanggal_selesai = period.end;

    Promise.resolve().then(() => {
      if (active) setUnmatchedLoading(true);
    });
    Promise.all([
      rekonsiliasiKasApi.list(params),
      rekonsiliasiKasApi.dailySummary({
        tanggal_mulai: period.start,
        tanggal_selesai: period.end,
      }),
    ])
      .then(([response, summaryResponse]) => {
        if (!active) return;
        setMutasis(response.data);
        setDailySummary(summaryResponse.data);
        setSelected(Object.fromEntries(
          response.data
            .filter(item => !item.transaksi_belanja && item.kandidat?.length)
            .map(item => [item.id, []])
        ));
        setSelectedAllocations(Object.fromEntries(
          response.data
            .filter(item => !item.transaksi_belanja && item.kandidat?.length)
            .map(item => [item.id, {}])
        ));
        setSelectedPOs(Object.fromEntries(
          response.data
            .filter(item => !item.transaksi_belanja && item.po_kandidat?.length)
            .map(item => [item.id, []])
        ));
      })
      .catch(e => {
        if (active) setError(e.response?.data?.detail || "Gagal memuat mutasi kas.");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    rekonsiliasiKasApi.unmatchedTransactions({
      tanggal_mulai: period.start,
      tanggal_selesai: period.end,
    })
      .then(response => {
        if (active) setUnmatchedTransactions(response.data);
      })
      .catch(e => {
        if (active) setError(e.response?.data?.detail || "Gagal memuat sisa transaksi belanja.");
      })
      .finally(() => {
        if (active) setUnmatchedLoading(false);
      });

    return () => { active = false; };
  }, [filter, period]);

  useEffect(() => {
    let active = true;
    rekonsiliasiKasApi.transfersWithoutNote({ bulan: transferMonth })
      .then(response => {
        if (!active) return;
        setPendingTransfers(response.data.items || []);
        setPendingTransferTotal(Number(response.data.total) || 0);
        setPendingTransferCount(Number(response.data.jumlah) || 0);
      })
      .catch(requestError => {
        if (active) setError(requestError.response?.data?.detail || "Gagal memuat transfer yang belum menjadi nota.");
      })
      .finally(() => {
        if (active) setPendingTransferLoading(false);
      });
    return () => { active = false; };
  }, [transferMonth]);

  useEffect(() => {
    if (!showAliasManager) return undefined;
    let active = true;
    Promise.all([
      rekonsiliasiKasApi.supplierAliases(),
      supplierApi.list({ is_active: true }),
    ])
      .then(([aliasResponse, supplierResponse]) => {
        if (!active) return;
        setSupplierAliases(aliasResponse.data);
        setActiveSuppliers(supplierResponse.data);
      })
      .catch(e => {
        if (active) setError(e.response?.data?.detail || "Gagal memuat alias supplier.");
      });
    return () => { active = false; };
  }, [showAliasManager]);

  useEffect(() => {
    let active = true;
    rekonsiliasiKasApi.classificationCategories()
      .then(categoriesResponse => {
        if (!active) return;
        setClassificationCategories(categoriesResponse.data);
        setClassificationRuleForm(previous => ({
          ...previous,
          kategori: previous.kategori || categoriesResponse.data[0]?.value || "",
        }));
      })
      .catch(e => {
        if (active) setError(e.response?.data?.detail || "Gagal memuat kategori klasifikasi.");
      });
    return () => { active = false; };
  }, []);

  useEffect(() => {
    if (!showClassificationRules) return undefined;
    let active = true;
    rekonsiliasiKasApi.classificationRules()
      .then(response => {
        if (active) setClassificationRules(response.data);
      })
      .catch(e => {
        if (active) setError(e.response?.data?.detail || "Gagal memuat aturan klasifikasi.");
      });
    return () => { active = false; };
  }, [showClassificationRules]);

  useEffect(() => {
    let active = true;
    const timers = [];
    Object.entries(candidateSearch).forEach(([mutasiId, value]) => {
      const query = value.trim();
      if (!query) return;
      timers.push(setTimeout(() => {
        Promise.allSettled([
          rekonsiliasiKasApi.candidates(mutasiId, query),
          rekonsiliasiKasApi.poCandidates(mutasiId, query),
          rekonsiliasiKasApi.invoiceCandidates(mutasiId, query),
        ])
          .then(([transactionResult, poResult, invoiceResult]) => {
            if (active) {
              const transactionItems = transactionResult.status === "fulfilled"
                ? transactionResult.value.data
                : [];
              const poItems = poResult.status === "fulfilled"
                ? poResult.value.data
                : [];
              const invoiceItems = invoiceResult.status === "fulfilled"
                ? invoiceResult.value.data
                : [];
              setSearchedCandidates(previous => ({
                ...previous,
                [mutasiId]: {
                  query,
                  items: transactionItems,
                  poItems,
                  invoiceItems,
                  allItems: [...new Map([
                    ...(previous[mutasiId]?.allItems || []),
                    ...transactionItems,
                  ].map(item => [item.id, item])).values()],
                  allPOItems: [...new Map([
                    ...(previous[mutasiId]?.allPOItems || []),
                    ...poItems,
                  ].map(item => [`${item.po_id}:${item.supplier_id}`, item])).values()],
                  allInvoiceItems: [...new Map([
                    ...(previous[mutasiId]?.allInvoiceItems || []),
                    ...invoiceItems,
                  ].map(item => [`${item.invoice_id}:${item.supplier_id}`, item])).values()],
                },
              }));
              const failures = [
                ["transaksi belanja", transactionResult],
                ["PO", poResult],
                ["invoice", invoiceResult],
              ].filter(([, result]) => result.status === "rejected");
              if (failures.length) {
                const detail = failures.map(([source, result]) => (
                  result.reason?.response?.data?.detail || `gagal mencari ${source}`
                ));
                setError(detail.join("; "));
              }
            }
          })
      }, 250));
    });
    return () => {
      active = false;
      timers.forEach(clearTimeout);
    };
  }, [candidateSearch]);

  const handleImport = async (event) => {
    const file = event.target.files?.[0];
    if (!file) return;
    setUploading(true);
    setError("");
    setMessage("");
    setImportWarnings([]);
    try {
      const formData = new FormData();
      formData.append("file", file);
      const response = await rekonsiliasiKasApi.import(formData);
      const report = response.data;
      setMessage(
        `${report.total_mutasi} baris terbaca; ${report.baris_digabung} baris pecahan digabung; `
        + `${report.diimpor} mutasi baru; ${report.sudah_pernah_diimpor} mutasi sebelumnya dilewati; `
        + `debit ${formatRupiah(report.total_debit)} dan kredit ${formatRupiah(report.total_kredit)}; `
        + `${report.cocok_otomatis} transaksi dicocokkan otomatis.`
      );
      setImportWarnings(report.peringatan_integritas || []);
      await load();
    } catch (e) {
      setError(e.response?.data?.detail || "Gagal mengimpor file mutasi.");
    } finally {
      setUploading(false);
      event.target.value = "";
    }
  };

  const handleAutoMatch = async () => {
    if (!confirm(
      "Jalankan pencocokan otomatis untuk semua mutasi yang belum cocok? " +
      "Pasangan yang memenuhi aturan sistem akan langsung dicatat dan masuk ke riwayat audit."
    )) return;
    setError("");
    setMessage("");
    try {
      const response = await rekonsiliasiKasApi.autoMatch();
      setMessage(`${response.data.cocok_otomatis} transaksi berhasil dicocokkan otomatis.`);
      await load();
    } catch (e) {
      setError(e.response?.data?.detail || "Gagal mencocokkan transaksi otomatis.");
    }
  };

  const handleCreateAlias = async (event) => {
    event.preventDefault();
    setError("");
    try {
      await rekonsiliasiKasApi.createSupplierAlias({
        alias: aliasForm.alias,
        supplier_id: Number(aliasForm.supplier_id),
      });
      const response = await rekonsiliasiKasApi.supplierAliases();
      setSupplierAliases(response.data);
      setAliasForm({ alias: "", supplier_id: "" });
    } catch (e) {
      setError(e.response?.data?.detail || "Gagal menyimpan alias supplier.");
    }
  };

  const handleToggleAliasLock = async (alias) => {
    setError("");
    try {
      await rekonsiliasiKasApi.updateSupplierAlias(alias.id, {
        is_locked: !alias.is_locked,
      });
      const response = await rekonsiliasiKasApi.supplierAliases();
      setSupplierAliases(response.data);
    } catch (e) {
      setError(e.response?.data?.detail || "Gagal memperbarui alias supplier.");
    }
  };

  const handleDeleteAlias = async (aliasId) => {
    if (!confirm("Hapus alias penerima ini?")) return;
    setError("");
    try {
      await rekonsiliasiKasApi.deleteSupplierAlias(aliasId);
      setSupplierAliases(previous => previous.filter(alias => alias.id !== aliasId));
    } catch (e) {
      setError(e.response?.data?.detail || "Gagal menghapus alias supplier.");
    }
  };

  const handleClassify = async (mutasi) => {
    const draft = classificationDraft[mutasi.id] || {};
    const kategori = draft.kategori || mutasi.saran_klasifikasi?.kategori;
    const catatan = (draft.catatan || "").trim();
    if (!kategori || !catatan) {
      setError("Pilih kategori dan isi alasan klasifikasi.");
      return;
    }
    if (!confirm(
      `Klasifikasikan mutasi ini sebagai ${classificationCategories.find(item => item.value === kategori)?.label || kategori}? Mutasi akan dikeluarkan dari tindak lanjut BLJ/PO.`
    )) return;
    setError("");
    setMessage("");
    try {
      await rekonsiliasiKasApi.classify(mutasi.id, { kategori, catatan });
      setMessage("Klasifikasi non-pembelian tersimpan.");
      setSelectedNonPurchase(previous => previous.filter(id => id !== mutasi.id));
      await load();
    } catch (e) {
      setError(e.response?.data?.detail || "Gagal menyimpan klasifikasi.");
    }
  };

  const handleClearClassification = async (mutasi) => {
    if (!confirm("Hapus klasifikasi ini dan kembalikan mutasi ke daftar tindak lanjut?")) return;
    setError("");
    try {
      await rekonsiliasiKasApi.clearClassification(mutasi.id);
      setMessage("Klasifikasi dihapus; mutasi kembali perlu ditinjau.");
      await load();
    } catch (e) {
      setError(e.response?.data?.detail || "Gagal menghapus klasifikasi.");
    }
  };

  const handleBulkClassify = async () => {
    const { kategori, catatan } = bulkClassification;
    if (!selectedNonPurchase.length || !kategori || !catatan.trim()) {
      setError("Pilih mutasi, kategori, dan isi alasan klasifikasi massal.");
      return;
    }
    if (!confirm(
      `Klasifikasikan ${selectedNonPurchase.length} mutasi sebagai ${classificationCategories.find(item => item.value === kategori)?.label || kategori}? Tindakan ini tercatat di audit.`
    )) return;
    setError("");
    try {
      const response = await rekonsiliasiKasApi.classifyBulk({
        mutasi_ids: selectedNonPurchase,
        kategori,
        catatan: catatan.trim(),
      });
      setMessage(`${response.data.jumlah_diklasifikasikan} mutasi diklasifikasikan.`);
      setSelectedNonPurchase([]);
      setBulkClassification({ kategori: "", catatan: "" });
      await load();
    } catch (e) {
      setError(e.response?.data?.detail || "Gagal melakukan klasifikasi massal.");
    }
  };

  const handleCreateClassificationRule = async (event) => {
    event.preventDefault();
    setError("");
    try {
      await rekonsiliasiKasApi.createClassificationRule(classificationRuleForm);
      const response = await rekonsiliasiKasApi.classificationRules();
      setClassificationRules(response.data);
      setClassificationRuleForm(previous => ({ ...previous, keyword: "" }));
    } catch (e) {
      setError(e.response?.data?.detail || "Gagal menyimpan aturan klasifikasi.");
    }
  };

  const handleToggleClassificationRule = async (rule) => {
    setError("");
    try {
      await rekonsiliasiKasApi.updateClassificationRule(rule.id, {
        is_active: !rule.is_active,
      });
      const response = await rekonsiliasiKasApi.classificationRules();
      setClassificationRules(response.data);
    } catch (e) {
      setError(e.response?.data?.detail || "Gagal memperbarui aturan klasifikasi.");
    }
  };

  const handleDeleteClassificationRule = async (rule) => {
    if (!confirm(`Hapus aturan kata kunci "${rule.keyword}"?`)) return;
    setError("");
    try {
      await rekonsiliasiKasApi.deleteClassificationRule(rule.id);
      setClassificationRules(previous => previous.filter(item => item.id !== rule.id));
    } catch (e) {
      setError(e.response?.data?.detail || "Gagal menghapus aturan klasifikasi.");
    }
  };

  const handleToggleAudit = async (mutasiId) => {
    const open = !visibleAudit[mutasiId];
    setVisibleAudit(previous => ({ ...previous, [mutasiId]: open }));
    if (!open || auditEntries[mutasiId]) return;
    setAuditLoading(previous => ({ ...previous, [mutasiId]: true }));
    try {
      const response = await rekonsiliasiKasApi.audit({ mutasi_id: mutasiId, limit: 50 });
      setAuditEntries(previous => ({ ...previous, [mutasiId]: response.data }));
    } catch (e) {
      setError(e.response?.data?.detail || "Gagal memuat riwayat audit.");
      setVisibleAudit(previous => ({ ...previous, [mutasiId]: false }));
    } finally {
      setAuditLoading(previous => ({ ...previous, [mutasiId]: false }));
    }
  };

  const handleToggleTransaction = (mutasi, candidate, checked) => {
    const transactionId = String(candidate.id);
    setSelected(previous => {
      const current = previous[mutasi.id] || [];
      return {
        ...previous,
        [mutasi.id]: checked
          ? [...current, transactionId]
          : current.filter(id => id !== transactionId),
      };
    });
    setSelectedAllocations(previous => {
      const current = { ...(previous[mutasi.id] || {}) };
      if (!checked) {
        delete current[transactionId];
        return { ...previous, [mutasi.id]: current };
      }
      const alreadyAllocatedCents = sumCents(Object.values(current));
      const transferRemainingCents = Math.max(
        toCents(mutasi.jumlah) - alreadyAllocatedCents,
        0,
      );
      const candidateRemainingCents = toCents(
        candidate.nominal_rekonsiliasi
          ?? candidate.sisa_belum_dibayar
          ?? candidate.total
          ?? 0,
      );
      current[transactionId] = Math.min(
        candidateRemainingCents,
        transferRemainingCents,
      ) / 100;
      return { ...previous, [mutasi.id]: current };
    });
  };

  const handleApplyCombination = (mutasi, transactionIds) => {
    const candidatesById = new Map((mutasi.kandidat || []).map(candidate => [candidate.id, candidate]));
    const candidates = transactionIds.map(id => candidatesById.get(id)).filter(Boolean);
    if (candidates.length !== transactionIds.length) {
      setError("Kandidat kombinasi tidak tersedia. Muat ulang periode lalu periksa kembali.");
      return;
    }
    setSelected(previous => ({
      ...previous,
      [mutasi.id]: transactionIds.map(id => String(id)),
    }));
    setSelectedAllocations(previous => ({
      ...previous,
      [mutasi.id]: Object.fromEntries(candidates.map(candidate => [
        String(candidate.id),
        Number(
          candidate.nominal_rekonsiliasi
            ?? candidate.sisa_belum_dibayar
            ?? candidate.total
            ?? 0,
        ).toFixed(2),
      ])),
    }));
  };

  const handleMatch = async (mutasiId) => {
    const transaksiIds = selected[mutasiId] || [];
    if (!transaksiIds.length) {
      setError("Pilih setidaknya satu transaksi belanja.");
      return;
    }
    const mutasi = mutasis.find(item => item.id === mutasiId);
    if (!mutasi) {
      setError("Mutasi tidak ditemukan pada periode yang sedang ditampilkan.");
      return;
    }
    const candidatePool = [
      ...(mutasi?.kandidat || []),
      ...(searchedCandidates[mutasiId]?.allItems || []),
    ];
    const selectedCandidates = [...new Map(candidatePool.map(item => [item.id, item])).values()]
      .filter(item => transaksiIds.includes(String(item.id)));
    const allocatedTotalCents = sumCents(
      transaksiIds.map(id => selectedAllocations[mutasiId]?.[id] || 0),
    );
    const transferAmountCents = toCents(mutasi.jumlah);
    if (!Number.isFinite(allocatedTotalCents) || !Number.isFinite(transferAmountCents)) {
      setError("Nominal mutasi atau alokasi tidak valid.");
      return;
    }
    if (allocatedTotalCents > transferAmountCents) {
      setError("Total alokasi BLJ tidak boleh melebihi nominal mutasi.");
      return;
    }
    const amountDifferenceCents = Math.abs(transferAmountCents - allocatedTotalCents);
    let note = "";
    if (amountDifferenceCents > 0) {
      note = window.prompt(
        `Alokasi ${formatRupiah(allocatedTotalCents / 100)} berbeda ${formatRupiah(amountDifferenceCents / 100)} dari mutasi. Catatan alasan wajib diisi:`,
        "",
      )?.trim() || "";
      if (!note) {
        setError("Catatan selisih wajib diisi untuk setiap selisih nominal.");
        return;
      }
    }
    setError("");
    setMessage("");
    try {
      await rekonsiliasiKasApi.match(mutasiId, {
        alokasi_transaksi: transaksiIds.map(id => ({
          transaksi_belanja_id: Number(id),
          jumlah_dialokasikan: Number(selectedAllocations[mutasiId]?.[id] || 0),
        })),
        catatan_selisih: note,
      });
      setMessage("Mutasi kas berhasil dicocokkan dengan transaksi belanja.");
      await load();
    } catch (e) {
      setError(e.response?.data?.detail || "Gagal mencocokkan transaksi.");
    }
  };

  const handleSuggestion = async (mutasiId) => {
    setSuggestionLoading(previous => ({ ...previous, [mutasiId]: true }));
    try {
      const response = await rekonsiliasiKasApi.suggestion(mutasiId);
      setSuggestions(previous => ({ ...previous, [mutasiId]: response.data }));
    } catch (e) {
      setError(e.response?.data?.detail || "Gagal menganalisis bukti mutasi.");
    } finally {
      setSuggestionLoading(previous => ({ ...previous, [mutasiId]: false }));
    }
  };

  const handleMatchInvoiceSuggestion = async (mutasiId) => {
    const suggestion = suggestions[mutasiId];
    const selectedIndex = selectedInvoiceSuggestion[mutasiId];
    const candidate = suggestion?.kandidat?.[selectedIndex];
    if (!candidate?.dapat_dipilih || !candidate.items?.length) {
      setError("Pilih kombinasi invoice yang belum dipakai mutasi lain.");
      return;
    }
    if (!confirm(
      `Cocokkan mutasi dengan ${candidate.items.length} item invoice senilai ${formatRupiah(candidate.total_nilai_beli)}? BLJ belum dibuat.`
    )) return;
    setError("");
    setMessage("");
    try {
      const response = await rekonsiliasiKasApi.matchInvoiceItems(
        mutasiId,
        candidate.items.map(item => item.invoice_detail_id),
      );
      setMessage(response.data.message);
      setSelectedInvoiceSuggestion(previous => {
        const next = { ...previous };
        delete next[mutasiId];
        return next;
      });
      await load();
    } catch (e) {
      const detail = e.response?.data?.detail;
      const errorText = typeof detail === "string"
        ? detail
        : [
          detail?.message || "Gagal mencocokkan item invoice.",
          ...(detail?.conflicts || []).map(conflict =>
            `${conflict.invoice} • ${conflict.item} sudah dipakai mutasi ${conflict.mutasi_id} (${conflict.tanggal}).`
          ),
        ].join(" ");
      setError(errorText);
      if (e.response?.status === 409) {
        await handleSuggestion(mutasiId);
      }
    }
  };

  const handleMatchPO = async (mutasiId) => {
    const mutasi = mutasis.find(item => item.id === mutasiId);
    const candidates = searchedCandidates[mutasiId]?.poItems
      ? [...new Map([
        ...(mutasi?.po_kandidat || []),
        ...(searchedCandidates[mutasiId].allPOItems || []),
      ].map(item => [`${item.po_id}:${item.supplier_id}`, item])).values()]
      : (mutasi?.po_kandidat || []);
    const selectedIds = selectedPOs[mutasiId] || [];
    const pos = candidates
      .filter(item => selectedIds.includes(`${item.po_id}:${item.supplier_id}`))
      .map(item => ({ po_id: item.po_id, supplier_id: item.supplier_id }));
    if (!pos.length) {
      setError("Pilih setidaknya satu PO dan supplier.");
      return;
    }
    if (new Set(pos.map(item => item.supplier_id)).size !== 1) {
      setError("Satu transfer hanya dapat menyetujui transaksi untuk satu supplier.");
      return;
    }
    if (!confirm(
      "Persetujuan ini akan mengubah transaksi estimasi PO menjadi transaksi aktual menggunakan qty dan harga PO, lalu mencatat pembayaran sebesar mutasi. Jika nominal transfer kurang, sisa hutang tetap terbuka."
    )) return;
    setError("");
    setMessage("");
    try {
      const response = await rekonsiliasiKasApi.matchPO(mutasiId, pos);
      setMessage(
        `${response.data.transaksi_dikonfirmasi.length} transaksi PO dikonfirmasi; pembayaran ${formatRupiah(response.data.jumlah_dibayar)} dicatat.`
      );
      await load();
    } catch (e) {
      setError(e.response?.data?.detail || "Gagal mencocokkan mutasi dengan PO.");
    }
  };

  const handleMatchInvoice = async (mutasiId) => {
    const invoices = (searchedCandidates[mutasiId]?.allInvoiceItems || []);
    const selectedIds = selectedInvoices[mutasiId] || [];
    const selections = invoices
      .filter(item => selectedIds.includes(`${item.invoice_id}:${item.supplier_id}`))
      .map(item => ({ invoice_id: item.invoice_id, supplier_id: item.supplier_id }));
    if (!selections.length) {
      setError("Pilih setidaknya satu invoice.");
      return;
    }
    if (new Set(selections.map(item => item.supplier_id)).size !== 1) {
      setError("Satu transfer hanya dapat dicocokkan untuk satu supplier.");
      return;
    }
    if (!confirm(
      "Cocokkan mutasi ini dengan invoice terpilih? Pembayaran akan dicatat ke hutang supplier terkait."
    )) return;
    setError("");
    setMessage("");
    try {
      const response = await rekonsiliasiKasApi.matchInvoice(mutasiId, selections);
      setMessage(`Invoice dicocokkan; pembayaran ${formatRupiah(response.data.jumlah_dibayar)} dicatat.`);
      await load();
    } catch (e) {
      setError(e.response?.data?.detail || "Gagal mencocokkan mutasi dengan invoice.");
    }
  };

  const handleApplyPOCombination = (mutasiId, combination) => {
    setSelectedPOs(previous => ({
      ...previous,
      [mutasiId]: combination.map(item => `${item.po_id}:${item.supplier_id}`),
    }));
  };

  const handleUnmatch = async (mutasiId) => {
    setError("");
    setMessage("");
    try {
      await rekonsiliasiKasApi.unmatch(mutasiId);
      setMessage("Pencocokan transaksi dibatalkan.");
      await load();
    } catch (e) {
      setError(e.response?.data?.detail || "Gagal membatalkan pencocokan.");
    }
  };

  return (
    <div>
      <div className="page-header">
        <div>
          <h1 className="page-title">🏦 Cocokkan Mutasi Kas</h1>
          <p className="page-subtitle">Telusuri transaksi, cocokkan bukti, dan periksa riwayat tindakan untuk kebutuhan audit.</p>
        </div>
      </div>

      <details className="card" style={{ marginBottom: 16, padding: 14 }}>
        <summary style={{ cursor: "pointer", fontWeight: 700 }}>Panduan singkat pencocokan dan audit</summary>
        <ol style={{ margin: "10px 0 0", paddingLeft: 22, fontSize: 13, lineHeight: 1.7 }}>
          <li>Pilih periode dan status, lalu cari berdasarkan uraian mutasi, nominal, supplier, nomor BLJ, PO, atau invoice.</li>
          <li>Anggap kandidat sebagai saran. Pastikan tanggal, nominal, supplier, dan bukti transaksi benar sebelum mencocokkan.</li>
          <li>Jika nominal berbeda, isi alasan selisih yang dapat ditelusuri; klasifikasi non-pembelian juga wajib memiliki alasan.</li>
          <li>Buka “Riwayat audit” untuk melihat waktu, pengguna, sumber, dan rincian perubahan.</li>
        </ol>
      </details>

      <div className="card" style={{ marginBottom: 16, padding: 16 }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "end", gap: 12, flexWrap: "wrap", marginBottom: 14 }}>
          <div>
            <h2 style={{ fontSize: 16, margin: "0 0 4px" }}>Ringkasan periode rekonsiliasi</h2>
            <div style={{ fontSize: 12, color: "var(--color-muted)" }}>
              Pilih minggu sebagai rentang awal, lalu sesuaikan tanggal mulai dan akhir di filter. Ringkasan ini mencakup seluruh transaksi dalam periode.
            </div>
          </div>
          <WeekRangePicker value={weekDate} onChange={handleWeekChange} />
        </div>
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(170px, 1fr))", gap: 10 }}>
          {[
            { label: "Total kas keluar", value: formatRupiah(weeklyTotals.debit), color: "#dc2626" },
            { label: "Kas masuk", value: formatRupiah(weeklyTotals.kredit), color: "#047857" },
            { label: "BLJ/PO dicocokkan", value: `${jumlahCocok} dari ${weeklyTotals.jumlahDebit} debit`, color: "#047857" },
            { label: "Non-pembelian", value: `${weeklyTotals.jumlahNonPembelian} mutasi • ${formatRupiah(weeklyTotals.nominalNonPembelian)}`, color: "#475569" },
            { label: "Perlu tindak lanjut", value: `${weeklyTotals.jumlahBelumCocok} mutasi • ${formatRupiah(weeklyTotals.nominalBelumCocok)}`, color: weeklyTotals.jumlahBelumCocok ? "#b91c1c" : "#047857" },
            { label: "Sisa BLJ belum dibayar", value: `${jumlahSisaBLJ} transaksi • ${formatRupiah(nominalSisaBLJ)}`, color: jumlahSisaBLJ ? "#b45309" : "#047857" },
          ].map(item => (
            <div key={item.label} style={{ border: "1px solid var(--color-border)", borderRadius: 10, padding: 12 }}>
              <div style={{ fontSize: 11, color: "var(--color-muted)" }}>{item.label}</div>
              <strong style={{ display: "block", marginTop: 5, color: item.color, fontSize: 15 }}>{item.value}</strong>
            </div>
          ))}
        </div>
      </div>

      {error && <div className="alert alert-error" style={{ marginBottom: 12 }} onClick={() => setError("")}>{error} ✕</div>}
      {message && <div className="alert alert-success" style={{ marginBottom: 12 }} onClick={() => setMessage("")}>✓ {message} ✕</div>}
      {importWarnings.length > 0 && (
        <div role="alert" style={{ marginBottom: 12, padding: 14, borderRadius: 8, color: "#92400e", background: "#fffbeb", border: "1px solid #fcd34d" }}>
          <strong>Perlu pemeriksaan integritas rekening koran:</strong>
          <ul style={{ margin: "8px 0 0", paddingLeft: 20 }}>
            {importWarnings.map((warning, index) => <li key={`${index}:${warning}`}>{warning}</li>)}
          </ul>
        </div>
      )}

      <div className="card" style={{ marginBottom: 16, padding: 18 }}>
        <label className="form-label" htmlFor="mutasi-file">Impor rekening koran (.xlsx atau .pdf)</label>
        <div style={{ display: "flex", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
          <input id="mutasi-file" type="file" accept=".xlsx,.pdf,application/pdf" onChange={handleImport} disabled={uploading} />
          <button className="btn btn-ghost" onClick={handleAutoMatch} disabled={uploading}>Cocokkan otomatis</button>
          {uploading && <span style={{ fontSize: 13, color: "var(--color-muted)" }}>Mengimpor dan membaca seluruh sheet...</span>}
        </div>
        <div style={{ fontSize: 12, color: "var(--color-muted)", marginTop: 8 }}>
          Debit dan kredit dibaca dari semua sheet Excel atau halaman PDF berbasis teks; deskripsi atau baris transaksi yang tersambung ke halaman berikutnya ikut dibaca. Kandidat BLJ dicari sejak 9 hari sebelum pembayaran sampai tanggal pembayaran; pencarian manual dapat menemukan transaksi di tanggal lain. Pencocokan otomatis memakai tanggal, nama supplier/alias, serta nominal yang sama. Pencocokan manual dapat menggabungkan beberapa transaksi untuk satu transfer atau menghubungkan satu transaksi ke beberapa transfer. PDF hasil scan belum didukung.
        </div>
      </div>

      <div className="card" style={{ marginBottom: 16, padding: 14 }}>
        <button
          type="button"
          className="btn btn-ghost"
          aria-expanded={showAliasManager}
          onClick={() => setShowAliasManager(value => !value)}
        >
          {showAliasManager ? "Tutup" : "Kelola"} alias penerima supplier
        </button>
        {showAliasManager && (
          <div style={{ marginTop: 14 }}>
            <p style={{ marginTop: 0, fontSize: 12, color: "var(--color-muted)" }}>
              Alias manual langsung dipercaya. Alias yang dipelajari dari pencocokan menjadi terkonfirmasi setelah dua kali dipilih; alias yang belum terkonfirmasi hanya menjadi petunjuk kandidat.
            </p>
            <form
              onSubmit={handleCreateAlias}
              style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "end", marginBottom: 14 }}
            >
              <div style={{ flex: "1 1 220px" }}>
                <label className="form-label" htmlFor="supplier-alias-name">Nama penerima/alias</label>
                <input
                  id="supplier-alias-name"
                  className="form-control"
                  value={aliasForm.alias}
                  onChange={event => setAliasForm(previous => ({ ...previous, alias: event.target.value }))}
                  required
                />
              </div>
              <div style={{ flex: "1 1 240px" }}>
                <label className="form-label" htmlFor="supplier-alias-supplier">Supplier tujuan</label>
                <select
                  id="supplier-alias-supplier"
                  className="form-control"
                  value={aliasForm.supplier_id}
                  onChange={event => setAliasForm(previous => ({ ...previous, supplier_id: event.target.value }))}
                  required
                >
                  <option value="">Pilih supplier</option>
                  {activeSuppliers.map(supplier => (
                    <option key={supplier.id} value={supplier.id}>{supplier.nama}</option>
                  ))}
                </select>
              </div>
              <button type="submit" className="btn btn-primary">Simpan alias manual</button>
            </form>
            {supplierAliases.length === 0 ? (
              <div style={{ fontSize: 12, color: "var(--color-muted)" }}>Belum ada alias penerima.</div>
            ) : (
              <div style={{ display: "grid", gap: 8 }}>
                {supplierAliases.map(alias => (
                  <div
                    key={alias.id}
                    style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, flexWrap: "wrap", borderTop: "1px solid var(--color-border)", paddingTop: 8 }}
                  >
                    <span style={{ fontSize: 13 }}>
                      <strong>{alias.alias}</strong> → {alias.supplier_nama}
                      {" "}• {alias.source === "manual" ? "manual" : `dipelajari ${alias.confirmation_count}x`}
                      {" "}• {alias.is_confirmed ? "terkonfirmasi" : "saran"}
                    </span>
                    <span style={{ display: "flex", gap: 6 }}>
                      <button
                        type="button"
                        className="btn btn-ghost btn-sm"
                        onClick={() => handleToggleAliasLock(alias)}
                      >
                        {alias.is_locked ? "Lepas kunci" : "Kunci alias"}
                      </button>
                      <button
                        type="button"
                        className="btn btn-ghost btn-sm"
                        onClick={() => handleDeleteAlias(alias.id)}
                      >
                        Hapus
                      </button>
                    </span>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}
      </div>

      <div className="card" style={{ marginBottom: 16, padding: 14 }}>
        <button
          type="button"
          className="btn btn-ghost"
          aria-expanded={showClassificationRules}
          onClick={() => setShowClassificationRules(value => !value)}
        >
          {showClassificationRules ? "Tutup" : "Kelola"} aturan saran non-pembelian
        </button>
        {showClassificationRules && (
          <div style={{ marginTop: 14 }}>
            <p style={{ marginTop: 0, fontSize: 12, color: "var(--color-muted)" }}>
              Aturan hanya memberi saran kategori. Mutasi tetap perlu disetujui dan diberi catatan; sistem tidak mengklasifikasikan otomatis.
            </p>
            <form
              onSubmit={handleCreateClassificationRule}
              style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "end", marginBottom: 14 }}
            >
              <div style={{ flex: "1 1 220px" }}>
                <label className="form-label" htmlFor="classification-keyword">Kata kunci deskripsi</label>
                <input
                  id="classification-keyword"
                  className="form-control"
                  value={classificationRuleForm.keyword}
                  onChange={event => setClassificationRuleForm(previous => ({ ...previous, keyword: event.target.value }))}
                  minLength={3}
                  required
                />
              </div>
              <div style={{ flex: "1 1 220px" }}>
                <label className="form-label" htmlFor="classification-category">Kategori saran</label>
                <select
                  id="classification-category"
                  className="form-control"
                  value={classificationRuleForm.kategori}
                  onChange={event => setClassificationRuleForm(previous => ({ ...previous, kategori: event.target.value }))}
                  required
                >
                  {classificationCategories.map(category => (
                    <option key={category.value} value={category.value}>{category.label}</option>
                  ))}
                </select>
              </div>
              <button type="submit" className="btn btn-primary">Tambah aturan</button>
            </form>
            {classificationRules.length === 0 ? (
              <div style={{ fontSize: 12, color: "var(--color-muted)" }}>Belum ada aturan saran.</div>
            ) : (
              <div style={{ display: "grid", gap: 8 }}>
                {classificationRules.map(rule => (
                  <div
                    key={rule.id}
                    style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, flexWrap: "wrap", borderTop: "1px solid var(--color-border)", paddingTop: 8 }}
                  >
                    <span style={{ fontSize: 13 }}>
                      <strong>{rule.keyword}</strong> → {classificationCategories.find(item => item.value === rule.kategori)?.label || rule.kategori}
                      {" "}• {rule.is_active ? "aktif" : "nonaktif"}
                    </span>
                    <span style={{ display: "flex", gap: 6 }}>
                      <button
                        type="button"
                        className="btn btn-ghost btn-sm"
                        onClick={() => handleToggleClassificationRule(rule)}
                      >
                        {rule.is_active ? "Nonaktifkan" : "Aktifkan"}
                      </button>
                      <button
                        type="button"
                        className="btn btn-ghost btn-sm"
                        onClick={() => handleDeleteClassificationRule(rule)}
                      >
                        Hapus
                      </button>
                    </span>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}
      </div>

      <div className="card" style={{ marginBottom: 16, padding: 14 }}>
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(190px, 1fr))", gap: 10, alignItems: "end" }}>
          <div>
            <label className="form-label" htmlFor="reconciliation-start-date">Tanggal mulai</label>
            <input
              id="reconciliation-start-date"
              type="date"
              className="form-control"
              value={period?.start || ""}
              onChange={event => handleCustomPeriodChange("start", event.target.value)}
            />
          </div>
          <div>
            <label className="form-label" htmlFor="reconciliation-end-date">Tanggal akhir</label>
            <input
              id="reconciliation-end-date"
              type="date"
              className="form-control"
              value={period?.end || ""}
              onChange={event => handleCustomPeriodChange("end", event.target.value)}
            />
          </div>
          <div>
            <label className="form-label" htmlFor="reconciliation-status-filter">Status pencocokan</label>
            <select id="reconciliation-status-filter" className="form-control" value={filter.status} onChange={event => handleStatusFilterChange(event.target.value)}>
              <option value="">Semua mutasi</option>
              <option value="arus_masuk">Arus kas masuk</option>
              <option value="perlu_tindak_lanjut">Perlu tindak lanjut</option>
              <option value="non_pembelian">Non-pembelian</option>
              <option value="belum_cocok">Belum dicocokkan (ada kandidat)</option>
              <option value="tidak_cocok">Tidak ada kandidat relevan</option>
              <option value="cocok">Sudah dicocokkan</option>
            </select>
          </div>
          <div>
            <label className="form-label" htmlFor="reconciliation-flow-filter">Jenis mutasi</label>
            <select
              id="reconciliation-flow-filter"
              className="form-control"
              value={flowFilter}
              onChange={event => setFlowFilter(event.target.value)}
            >
              <option value="">Semua jenis</option>
              <option value="debit">Kas keluar</option>
              <option value="kredit">Kas masuk</option>
            </select>
          </div>
          <div>
            <label className="form-label" htmlFor="reconciliation-search">Cari dalam hasil periode</label>
            <input
              id="reconciliation-search"
              type="search"
              className="form-control"
              value={searchText}
              onChange={event => setSearchText(event.target.value)}
              placeholder="Uraian, nominal, supplier, BLJ, PO, invoice..."
            />
          </div>
          <div>
            <label className="form-label" htmlFor="reconciliation-min-amount">Nominal minimum</label>
            <input
              id="reconciliation-min-amount"
              type="number"
              min="0"
              step="0.01"
              className="form-control"
              value={amountFilter.min}
              onChange={event => setAmountFilter(previous => ({ ...previous, min: event.target.value }))}
              placeholder="Tanpa batas minimum"
            />
          </div>
          <div>
            <label className="form-label" htmlFor="reconciliation-max-amount">Nominal maksimum</label>
            <input
              id="reconciliation-max-amount"
              type="number"
              min="0"
              step="0.01"
              className="form-control"
              value={amountFilter.max}
              onChange={event => setAmountFilter(previous => ({ ...previous, max: event.target.value }))}
              placeholder="Tanpa batas maksimum"
            />
          </div>
          <button
            type="button"
            className="btn btn-ghost"
            onClick={handleResetFilters}
          >
            Reset semua filter
          </button>
        </div>
        <div style={{ marginTop: 8, fontSize: 12, color: "var(--color-muted)" }} aria-live="polite">
          Menampilkan {visibleMutasis.length} dari {mutasis.length} mutasi pada hasil periode ini.
          {invalidDateRange && (
            <span style={{ display: "block", color: "#b91c1c", marginTop: 4 }}>
              Tanggal mulai harus sama dengan atau sebelum tanggal akhir.
            </span>
          )}
          {invalidAmountRange && (
            <span style={{ display: "block", color: "#b91c1c", marginTop: 4 }}>
              Nominal minimum tidak boleh lebih besar daripada nominal maksimum.
            </span>
          )}
        </div>
      </div>

      {selectedNonPurchase.length > 0 && (
        <div className="card" style={{ marginBottom: 16, padding: 14 }}>
          <strong>{selectedNonPurchase.length} mutasi dipilih untuk klasifikasi massal</strong>
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(220px, 1fr))", gap: 10, alignItems: "end", marginTop: 10 }}>
            <div>
              <label className="form-label" htmlFor="bulk-classification-category">Kategori</label>
              <select
                id="bulk-classification-category"
                className="form-control"
                value={bulkClassification.kategori}
                onChange={event => setBulkClassification(previous => ({ ...previous, kategori: event.target.value }))}
                required
              >
                <option value="">Pilih kategori</option>
                {classificationCategories.map(category => (
                  <option key={category.value} value={category.value}>{category.label}</option>
                ))}
              </select>
            </div>
            <div>
              <label className="form-label" htmlFor="bulk-classification-note">Alasan untuk semua mutasi</label>
              <input
                id="bulk-classification-note"
                className="form-control"
                value={bulkClassification.catatan}
                onChange={event => setBulkClassification(previous => ({ ...previous, catatan: event.target.value }))}
                required
              />
            </div>
            <button type="button" className="btn btn-primary" onClick={handleBulkClassify}>Konfirmasi klasifikasi</button>
            <button type="button" className="btn btn-ghost" onClick={() => setSelectedNonPurchase([])}>Batalkan pilihan</button>
          </div>
        </div>
      )}

      <section className="card" style={{ marginBottom: 16, padding: 14 }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
          <div>
            <strong>Transfer belum jadi nota</strong>
            <div style={{ fontSize: 12, color: "var(--color-muted)", marginTop: 3 }}>
              Debit supplier yang belum tertaut ke BLJ aktual: {pendingTransferCount} baris · {formatRupiah(pendingTransferTotal)}
            </div>
          </div>
          <label style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 12 }}>
            Bulan
            <input
              type="month"
              className="form-control"
              value={transferMonth}
              onChange={event => setTransferMonth(event.target.value)}
            />
          </label>
        </div>
        {pendingTransferLoading ? (
          <div style={{ marginTop: 12, fontSize: 12, color: "var(--color-muted)" }}>Memuat transfer...</div>
        ) : pendingTransfers.length === 0 ? (
          <div style={{ marginTop: 12, fontSize: 12, color: "var(--color-muted)" }}>Tidak ada transfer pembelian yang menunggu nota untuk bulan ini.</div>
        ) : (
          <div style={{ overflowX: "auto", marginTop: 12 }}>
            <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12 }}>
              <thead>
                <tr>
                  <th style={{ textAlign: "left", padding: 8 }}>Tanggal / Mutasi</th>
                  <th style={{ textAlign: "left", padding: 8 }}>Supplier / Deskripsi</th>
                  <th style={{ textAlign: "right", padding: 8 }}>Nominal transfer</th>
                  <th style={{ textAlign: "left", padding: 8 }}>Tindak lanjut</th>
                </tr>
              </thead>
              <tbody>
                {pendingTransfers.map(transfer => {
                  const poLinks = [
                    ...transfer.po_links,
                    ...transfer.transaksi_estimasi.map(estimate => ({
                      po_id: estimate.po_id,
                      nomor_po: `PO terkait ${estimate.nomor_transaksi}`,
                    })),
                  ].filter((po, index, rows) => rows.findIndex(item => item.po_id === po.po_id) === index);
                  const hasPO = poLinks.length > 0;
                  const createNoteHref = `/belanja/create?${new URLSearchParams({
                    mutasi_id: String(transfer.id),
                    tanggal_belanja: transfer.tanggal,
                    supplier_id: transfer.supplier_id ? String(transfer.supplier_id) : "",
                    jumlah_transfer: String(transfer.jumlah),
                    bulan_sudah_dilaporkan: String(transfer.bulan_sudah_dilaporkan),
                  }).toString()}`;
                  return (
                    <tr key={transfer.id} style={{ borderTop: "1px solid var(--color-border)" }}>
                      <td style={{ padding: 8 }}>{formatDate(transfer.tanggal)}<br /><strong>Mutasi #{transfer.id}</strong></td>
                      <td style={{ padding: 8 }}>
                        {transfer.supplier_nama || "Supplier belum teridentifikasi"}
                        <div style={{ color: "var(--color-muted)", marginTop: 3 }}>{transfer.deskripsi}</div>
                      </td>
                      <td style={{ padding: 8, textAlign: "right", fontWeight: 700 }}>{formatRupiah(transfer.jumlah)}</td>
                      <td style={{ padding: 8 }}>
                        {transfer.bulan_sudah_dilaporkan && (
                          <div style={{ color: "#b91c1c", marginBottom: 6 }}>
                            Peringatan: bulan ini sudah ditandai pernah dilaporkan/ditutup.
                          </div>
                        )}
                        {hasPO ? (
                          <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                            {poLinks.map(po => (
                              <Link key={po.po_id} href={`/po/${po.po_id}#supplier-receipts`} className="btn btn-primary btn-sm">
                                Catat nota · {po.nomor_po}
                              </Link>
                            ))}
                          </div>
                        ) : (
                          <div>
                            <Link href={createNoteHref} className="btn btn-primary btn-sm">Buat nota dari transfer</Link>
                            <div style={{ color: "var(--color-muted)", marginTop: 5 }}>
                              Nota wajib dialokasikan penuh ke qty PO. Jika PO belum ada, buat PO terlebih dahulu.
                            </div>
                          </div>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <details className="card" style={{ marginBottom: 16, padding: 14 }}>
        <summary style={{ cursor: "pointer", fontWeight: 700 }}>
          BLJ dengan sisa belum dibayar pada periode • {jumlahSisaBLJ} transaksi • {formatRupiah(nominalSisaBLJ)}
        </summary>
        {unmatchedLoading ? (
          <div style={{ marginTop: 10, fontSize: 12, color: "var(--color-muted)" }}>Memuat sisa transaksi belanja...</div>
        ) : unmatchedTransactions.length === 0 ? (
          <div style={{ marginTop: 10, fontSize: 12, color: "var(--color-muted)" }}>Tidak ada sisa BLJ dalam jendela tanggal periode ini.</div>
        ) : (
          <div style={{ overflowX: "auto", marginTop: 10 }}>
            <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12 }}>
              <thead>
                <tr>
                  <th style={{ textAlign: "left", padding: 8 }}>Tanggal / BLJ</th>
                  <th style={{ textAlign: "left", padding: 8 }}>Supplier / item</th>
                  <th style={{ textAlign: "right", padding: 8 }}>Total</th>
                  <th style={{ textAlign: "right", padding: 8 }}>Sudah dibayar</th>
                  <th style={{ textAlign: "right", padding: 8 }}>Sisa hutang</th>
                </tr>
              </thead>
              <tbody>
                {unmatchedTransactions.slice(0, 100).map(transaction => (
                  <tr key={transaction.id} style={{ borderTop: "1px solid var(--color-border)" }}>
                    <td style={{ padding: 8 }}>{formatDate(transaction.tanggal_belanja)}<br /><strong>{transaction.nomor_transaksi}</strong></td>
                    <td style={{ padding: 8 }}>{transaction.supplier_nama || "Tanpa supplier"}<br />{transaction.items.map(item => `${item.nama_item} ${item.qty} ${item.satuan || ""}`).join("; ")}</td>
                    <td style={{ padding: 8, textAlign: "right" }}>{formatRupiah(transaction.total)}</td>
                    <td style={{ padding: 8, textAlign: "right" }}>{formatRupiah(transaction.jumlah_terbayar)}</td>
                    <td style={{ padding: 8, textAlign: "right", fontWeight: 700 }}>{formatRupiah(transaction.sisa_belum_dibayar)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {unmatchedTransactions.length > 100 && (
              <div style={{ marginTop: 8, fontSize: 12, color: "var(--color-muted)" }}>
                Menampilkan 100 dari {unmatchedTransactions.length} transaksi.
              </div>
            )}
          </div>
        )}
      </details>

      {loading ? (
        <div className="card" style={{ textAlign: "center", padding: 40 }}>
          <div className="spinner" style={{ width: 32, height: 32, margin: "auto" }} />
        </div>
      ) : invalidDateRange ? (
        <div className="card" style={{ textAlign: "center", padding: 40, color: "#b91c1c" }}>
          Rentang tanggal tidak valid. Perbaiki tanggal mulai atau tanggal akhir untuk memuat mutasi.
        </div>
      ) : invalidAmountRange ? (
        <div className="card" style={{ textAlign: "center", padding: 40, color: "#b91c1c" }}>
          Rentang nominal tidak valid. Nominal minimum harus sama dengan atau lebih kecil daripada nominal maksimum.
        </div>
      ) : mutasis.length === 0 ? (
        <div className="card" style={{ textAlign: "center", padding: 40, color: "var(--color-muted)" }}>
          Belum ada mutasi pada filter ini. Unggah rekening koran XLSX atau PDF untuk mulai mencocokkan transaksi.
        </div>
      ) : visibleMutasis.length === 0 ? (
        <div className="card" style={{ textAlign: "center", padding: 40, color: "var(--color-muted)" }}>
          Tidak ada mutasi yang cocok dengan pencarian. Coba kata kunci lain atau hapus pencarian.
        </div>
      ) : (
        <div style={{ display: "grid", gap: 10 }}>
          {visibleMutasis.map(mutasi => {
            const matchedTransactions = mutasi.transaksi_belanja_list || (mutasi.transaksi_belanja ? [mutasi.transaksi_belanja] : []);
            const matchedPOs = mutasi.po_list || [];
            const matchedInvoiceItems = mutasi.invoice_item_matches || [];
            const matched = matchedTransactions.length > 0 || matchedPOs.length > 0 || matchedInvoiceItems.length > 0;
            const isCredit = mutasi.jenis === "kredit";
            const isNonPurchase = mutasi.status_final === "non_pembelian";
            const poCandidates = mutasi.po_kandidat || [];
            const transactionCandidates = mutasi.kandidat || [];
            const hasRelevantTransaction = transactionCandidates.some(item =>
              item.penerima_cocok
              || item.nomor_referensi_cocok
              || item.nomor_po_cocok
              || item.kemiripan_nama >= 65
              || item.kemiripan_item >= 70
              || item.kemiripan_lokasi_po >= 85
              || item.nominal_sama
            );
            const selectedIds = selected[mutasi.id] || [];
            const selectedPOIds = selectedPOs[mutasi.id] || [];
            const search = (candidateSearch[mutasi.id] || "").trim();
            const searchResult = searchedCandidates[mutasi.id];
            const visibleCandidates = search && searchResult?.query === search
              ? searchResult.items
              : (mutasi.kandidat || []).filter(item => (
                search
                  ? `${item.nomor_transaksi} ${item.supplier_nama || ""}`.toLocaleLowerCase("id").includes(search.toLocaleLowerCase("id"))
                  : item.penerima_cocok
                    || item.nomor_referensi_cocok
                    || item.nomor_po_cocok
                    || item.kemiripan_nama >= 65
                    || item.kemiripan_item >= 70
                    || item.kemiripan_lokasi_po >= 85
                    || item.nominal_sama
              ));
            const visiblePOCandidates = search && searchResult?.query === search
              ? (searchResult.poItems || [])
              : poCandidates;
            const visibleInvoiceCandidates = search && searchResult?.query === search
              ? (searchResult.invoiceItems || [])
              : [];
            const hasCandidates = hasRelevantTransaction
              || poCandidates.length > 0
              || visibleCandidates.length > 0
              || visiblePOCandidates.length > 0
              || visibleInvoiceCandidates.length > 0;
            const selectedPOSupplierIds = [...new Set(
              visiblePOCandidates
                .filter(po => selectedPOIds.includes(`${po.po_id}:${po.supplier_id}`))
                .map(po => String(po.supplier_id))
            )];
            const candidatePool = [
              ...(mutasi.kandidat || []),
              ...(searchResult?.allItems || []),
            ];
            const selectedCandidates = [...new Map(candidatePool.map(item => [item.id, item])).values()]
              .filter(item => selectedIds.includes(String(item.id)));
            const selectedCandidate = selectedCandidates[0];
            const selectedTotal = sumCents(selectedCandidates.map(item =>
              item.nominal_rekonsiliasi
                ?? item.sisa_belum_dibayar
                ?? item.total
                ?? 0,
            )) / 100;
            const matchedAllocationTotal = sumCents(
              matchedTransactions.map(item => item.jumlah_dialokasikan || 0),
            ) / 100;
            const matchedAllocationsKnown = matchedTransactions.length > 0
              && matchedTransactions.every(item => item.jumlah_dialokasikan != null);
            const resolvedStatus = matched || isCredit || isNonPurchase;
            const statusColor = resolvedStatus ? "#047857" : hasCandidates ? "#b45309" : "#b91c1c";
            return (
              <div key={mutasi.id} className="card" style={{ padding: 16, borderLeft: `4px solid ${resolvedStatus ? "#10b981" : hasCandidates ? "#f59e0b" : "#ef4444"}` }}>
                <div style={{ display: "flex", justifyContent: "space-between", gap: 16, flexWrap: "wrap" }}>
                  <div style={{ flex: "1 1 360px", minWidth: 0 }}>
                    <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap", marginBottom: 6 }}>
                      {mutasi.status_final === "perlu_tindak_lanjut" && (
                        <input
                          type="checkbox"
                          aria-label={`Pilih ${formatRupiah(mutasi.jumlah)} untuk klasifikasi massal`}
                          checked={selectedNonPurchase.includes(mutasi.id)}
                          onChange={event => setSelectedNonPurchase(previous => (
                            event.target.checked
                              ? [...new Set([...previous, mutasi.id])]
                              : previous.filter(id => id !== mutasi.id)
                          ))}
                        />
                      )}
                      <strong>{formatDate(mutasi.tanggal)}{mutasi.waktu ? ` • ${mutasi.waktu.slice(11, 19)}` : ""}</strong>
                      <span style={{
                        borderRadius: 99, padding: "2px 9px", fontSize: 11, fontWeight: 700,
                        color: statusColor,
                        background: resolvedStatus ? "rgba(16,185,129,0.1)" : hasCandidates ? "rgba(245,158,11,0.12)" : "rgba(239,68,68,0.1)",
                      }}>
                        {mutasi.status_final_label}
                      </span>
                    </div>
                    <div style={{ fontSize: 13, whiteSpace: "pre-line", color: "var(--color-text)" }}>{mutasi.deskripsi || "—"}</div>
                    <div style={{ fontSize: 11, color: "var(--color-muted)", marginTop: 5 }}>
                      {mutasi.sumber_sheet || "Rekening koran"}{mutasi.saldo != null ? ` • Saldo ${formatRupiah(mutasi.saldo)}` : ""}
                    </div>
                  </div>
                  <div style={{ textAlign: "right", flexShrink: 0 }}>
                    <div style={{ fontWeight: 900, fontSize: 18, color: isCredit ? "#047857" : "#dc2626" }}>
                      {isCredit ? "+" : "−"}{formatRupiah(mutasi.jumlah)}
                    </div>
                  </div>
                </div>

                {matched ? (
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, flexWrap: "wrap", marginTop: 14, paddingTop: 12, borderTop: "1px solid var(--color-border)" }}>
                    <div style={{ fontSize: 13 }}>
                      {matchedTransactions.map((transaction, index) => (
                        <div key={transaction.id}>
                          <strong>{transaction.nomor_transaksi}</strong> • {formatDate(transaction.tanggal_belanja)} • {transaction.supplier_nama || "Tanpa supplier"} • Total {formatRupiah(transaction.total)}
                          {transaction.jumlah_dialokasikan != null && <> • Dibayar transfer ini {formatRupiah(transaction.jumlah_dialokasikan)}</>}
                          {transaction.sisa_belum_dibayar != null && <> • Sisa {formatRupiah(transaction.sisa_belum_dibayar)}</>}
                          {index === matchedTransactions.length - 1 && (
                            <div style={{ marginTop: 5, color: "var(--color-muted)" }}>
                              {matchedAllocationsKnown
                                ? `Total alokasi mutasi ${formatRupiah(matchedAllocationTotal)} • ${formatSelisihTransfer(mutasi.jumlah, matchedAllocationTotal)}`
                                : "Total alokasi mutasi tidak diketahui; nominal BLJ tidak dibandingkan dengan mutasi."}
                            </div>
                          )}
                        </div>
                      ))}
                      {matchedPOs.map(po => (
                        <div key={`${po.po_id}:${po.supplier_id}`} style={{ marginTop: 8 }}>
                          <strong>{po.nomor_po}</strong> • {formatDate(po.tanggal_po)} • {po.supplier_nama} • {po.dapur}
                          <div style={{ color: "var(--color-muted)", marginTop: 3 }}>
                            Estimasi PO supplier {formatRupiah(po.total_estimasi)} • Selisih dari transfer {formatRupiah(Math.abs(Number(mutasi.jumlah) - Number(po.total_estimasi)))}
                          </div>
                          <div style={{ color: "var(--color-muted)", fontSize: 12 }}>
                            {po.items.map(item => `${item.nama_item}: ${item.qty} ${item.satuan || ""}`).join("; ")}
                          </div>
                        </div>
                      ))}
                      {matchedInvoiceItems.length > 0 && (
                        <div style={{ marginTop: 8 }}>
                          <strong>Mutasi cocok ke invoice; BLJ belum ada</strong>
                          {matchedInvoiceItems.map(item => (
                            <div key={item.invoice_detail_id} style={{ marginTop: 4 }}>
                              {item.invoice} • {item.nama_item} • Qty {item.qty_realisasi} × {formatRupiah(item.harga_beli)} = {formatRupiah(item.nilai_beli)} • Supplier sumber {item.supplier_sumber || "—"} • {item.blj_status}
                            </div>
                          ))}
                        </div>
                      )}
                      {matchedPOs.length > 1 && (
                        <div style={{ marginTop: 8, fontWeight: 700 }}>
                          Estimasi gabungan PO {formatRupiah(matchedPOs.reduce((total, po) => total + Number(po.total_estimasi || 0), 0))} • Selisih {formatRupiah(Math.abs(Number(mutasi.jumlah) - matchedPOs.reduce((total, po) => total + Number(po.total_estimasi || 0), 0)))}
                        </div>
                      )}
                    </div>
                    {matchedTransactions.some(transaction => transaction.po_receipt_confirmed) ? (
                      <div style={{ fontSize: 12, color: "var(--color-muted)", maxWidth: 280 }}>
                        Receipt PO dan pembayaran sudah dikonfirmasi; tautan rekonsiliasi tidak dapat dibatalkan di sini.
                      </div>
                    ) : (
                      <button className="btn btn-ghost btn-sm" onClick={() => handleUnmatch(mutasi.id)}>Batalkan pencocokan</button>
                    )}
                  </div>
                ) : isNonPurchase ? (
                  <div style={{ marginTop: 14, paddingTop: 12, borderTop: "1px solid var(--color-border)", display: "flex", justifyContent: "space-between", gap: 12, flexWrap: "wrap" }}>
                    <div style={{ fontSize: 13 }}>
                      <strong>{mutasi.non_pembelian_label || "Non-pembelian"}</strong>
                      <div style={{ marginTop: 4, color: "var(--color-muted)" }}>{mutasi.non_pembelian_catatan}</div>
                    </div>
                    <button className="btn btn-ghost btn-sm" onClick={() => handleClearClassification(mutasi)}>Kembalikan ke tindak lanjut</button>
                  </div>
                ) : isCredit ? null : (
                  <div style={{ display: "flex", gap: 8, alignItems: "end", flexWrap: "wrap", marginTop: 14, paddingTop: 12, borderTop: "1px solid var(--color-border)" }}>
                    <div style={{ flex: "1 1 100%" }}>
                      <button
                        type="button"
                        className="btn btn-ghost btn-sm"
                        disabled={Boolean(suggestionLoading[mutasi.id])}
                        onClick={() => handleSuggestion(mutasi.id)}
                      >
                        {suggestionLoading[mutasi.id] ? "Menganalisis bukti..." : "Analisis kecocokan invoice dan BLJ"}
                      </button>
                      {suggestions[mutasi.id] && (
                        <div style={{ marginTop: 8, padding: 10, border: "1px solid var(--color-border)", borderRadius: 8 }}>
                          <strong>{suggestions[mutasi.id].status}</strong>
                          {" "}• Keyakinan {suggestions[mutasi.id].keyakinan}
                          {suggestions[mutasi.id].parse && (
                            <div style={{ marginTop: 4, fontSize: 12, color: "var(--color-muted)" }}>
                              Petunjuk: penerima {suggestions[mutasi.id].parse.penerima || "—"}; item jangkar {suggestions[mutasi.id].parse.item_jangkar?.join(", ") || "—"}; dapur {suggestions[mutasi.id].parse.dapur?.join(", ") || "—"}; tanggal dugaan {suggestions[mutasi.id].parse.tanggal_petunjuk || "—"}.
                            </div>
                          )}
                          {suggestions[mutasi.id].dasar?.map(reason => (
                            <div key={reason} style={{ marginTop: 4, fontSize: 12 }}>{reason}</div>
                          ))}
                          {suggestions[mutasi.id].kandidat?.map((candidate, index) => (
                            <div key={`${mutasi.id}:suggestion:${index}`} style={{ marginTop: 8, paddingTop: 8, borderTop: "1px solid var(--color-border)" }}>
                              <strong>{candidate.status || candidate.nomor_transaksi || candidate.supplier || candidate.deskripsi || `Kandidat ${index + 1}`}</strong>
                              {candidate.total_nilai_beli != null && (
                                <span> • Nilai beli {formatRupiah(candidate.total_nilai_beli)} • Selisih {formatRupiah(candidate.selisih || 0)}</span>
                              )}
                              {candidate.items?.some(item => item.invoice) && (
                                <div style={{ marginTop: 6 }}>
                                  <label style={{ display: "flex", gap: 6, alignItems: "center", fontSize: 12 }}>
                                    <input
                                      type="radio"
                                      name={`invoice-combination-${mutasi.id}`}
                                      checked={selectedInvoiceSuggestion[mutasi.id] === index}
                                      disabled={!candidate.dapat_dipilih}
                                      onChange={() => setSelectedInvoiceSuggestion(previous => ({
                                        ...previous,
                                        [mutasi.id]: index,
                                      }))}
                                    />
                                    {candidate.dapat_dipilih
                                      ? "Pilih kombinasi ini"
                                      : "Tidak dapat dipilih: ada item yang sudah dipakai mutasi lain"}
                                  </label>
                                  {candidate.items.some(item => item.terpakai_oleh) && (
                                    <div style={{ marginTop: 4, color: "#b91c1c", fontSize: 11 }}>
                                      {candidate.items.filter(item => item.terpakai_oleh).map(item =>
                                        `${item.invoice} • ${item.nama_item} sudah dipakai mutasi ${item.terpakai_oleh.mutasi_id} (${item.terpakai_oleh.tanggal})`
                                      ).join("; ")}
                                    </div>
                                  )}
                                  <div style={{ overflowX: "auto", marginTop: 6 }}>
                                    <table style={{ width: "100%", fontSize: 11, borderCollapse: "collapse" }}>
                                      <thead>
                                        <tr>
                                          <th align="left">Invoice</th>
                                          <th align="left">Item</th>
                                          <th align="right">Qty</th>
                                          <th align="right">H. Beli</th>
                                          <th align="right">Nilai beli</th>
                                          <th align="left">Supplier sumber</th>
                                          <th align="left">BLJ tertaut</th>
                                        </tr>
                                      </thead>
                                      <tbody>
                                        {candidate.items.map((item, itemIndex) => (
                                          <tr key={`${item.invoice_id}:${itemIndex}`}>
                                            <td>{item.invoice}</td>
                                            <td>{item.nama_item}</td>
                                            <td align="right">{item.qty_digunakan}</td>
                                            <td align="right">{formatRupiah(item.harga_beli)}</td>
                                            <td align="right">{formatRupiah(item.nilai_beli)}</td>
                                            <td>{item.supplier_sumber || "—"}</td>
                                            <td>{item.blj?.length ? item.blj.map(blj => blj.nomor_transaksi).join(", ") : "Belum ditemukan"}</td>
                                          </tr>
                                        ))}
                                      </tbody>
                                    </table>
                                  </div>
                                </div>
                              )}
                              {candidate.transaksi_ids?.length > 0 && candidate.items?.length > 0 && (
                                <div style={{ marginTop: 6 }}>
                                  <div style={{ fontSize: 12, color: "var(--color-muted)", marginBottom: 4 }}>
                                    Kombinasi BLJ supplier yang sama:
                                  </div>
                                  {candidate.items.map(item => (
                                    <div key={item.id} style={{ fontSize: 12, marginTop: 3 }}>
                                      <strong>{item.nomor_transaksi}</strong> • {formatDate(item.tanggal_belanja)} • {item.supplier || "Tanpa supplier"} • {formatRupiah(item.total)}
                                    </div>
                                  ))}
                                  <button
                                    type="button"
                                    className="btn btn-primary btn-sm"
                                    style={{ marginTop: 8 }}
                                    onClick={() => handleApplyCombination(mutasi, candidate.transaksi_ids)}
                                  >
                                    Pilih kombinasi BLJ ini
                                  </button>
                                </div>
                              )}
                              {candidate.peringatan?.map(warning => (
                                <div key={warning} style={{ marginTop: 4, color: "#92400e", fontSize: 11 }}>{warning}</div>
                              ))}
                            </div>
                          ))}
                          {suggestions[mutasi.id].kandidat_lain_dipotong > 0 && (
                            <div style={{ marginTop: 6, fontSize: 11, color: "var(--color-muted)" }}>
                              {suggestions[mutasi.id].kandidat_lain_dipotong} kandidat lain tidak ditampilkan.
                            </div>
                          )}
                          {suggestions[mutasi.id].kandidat?.some(candidate =>
                            candidate.items?.some(item => item.invoice)
                          ) && (
                            <button
                              type="button"
                              className="btn btn-primary btn-sm"
                              style={{ marginTop: 8 }}
                              disabled={
                                selectedInvoiceSuggestion[mutasi.id] == null
                                || !suggestions[mutasi.id].kandidat[selectedInvoiceSuggestion[mutasi.id]]?.dapat_dipilih
                              }
                              onClick={() => handleMatchInvoiceSuggestion(mutasi.id)}
                            >
                              Cocokkan kombinasi invoice (BLJ belum dibuat)
                            </button>
                          )}
                        </div>
                      )}
                    </div>
                    {mutasi.alasan_tindak_lanjut && (
                      <div style={{ flex: "1 1 100%", padding: 10, borderRadius: 8, background: "#fffbeb", color: "#92400e", fontSize: 12 }}>
                        <strong>Tindak lanjut:</strong> {mutasi.alasan_tindak_lanjut}
                      </div>
                    )}
                    <div style={{ flex: "1 1 320px" }}>
                      {mutasi.kombinasi_nominal_pas?.length > 0 && (
                        <div style={{ marginBottom: 10, padding: 10, border: "1px solid #bbf7d0", background: "#f0fdf4", borderRadius: 8 }}>
                          <strong style={{ fontSize: 12 }}>Kombinasi BLJ dengan sisa nominal pas</strong>
                          <div style={{ fontSize: 11, color: "var(--color-muted)", margin: "4px 0 8px" }}>
                            Ini saran pencarian terbatas berdasarkan saldo BLJ yang belum dibayar; pastikan penerima dan rincian sebelum menyimpan.
                          </div>
                          {mutasi.kombinasi_nominal_pas.map((combination, index) => {
                            const candidateMap = new Map((mutasi.kandidat || []).map(candidate => [candidate.id, candidate]));
                            const names = combination
                              .map(id => candidateMap.get(id))
                              .filter(Boolean)
                              .map(candidate => candidate.nomor_transaksi);
                            return (
                              <button
                                key={`${mutasi.id}:combination:${index}`}
                                type="button"
                                className="btn btn-ghost btn-sm"
                                style={{ margin: "0 6px 6px 0" }}
                                onClick={() => handleApplyCombination(mutasi, combination)}
                              >
                                {names.join(" + ")}
                              </button>
                            );
                          })}
                        </div>
                      )}
                      <label className="form-label">Cari supplier untuk mencocokkan 3 sumber</label>
                      <input
                        className="form-control"
                        type="search"
                        placeholder="Nama supplier, nomor BLJ, PO, atau invoice..."
                        value={candidateSearch[mutasi.id] || ""}
                        onChange={e => setCandidateSearch(p => ({ ...p, [mutasi.id]: e.target.value }))}
                        style={{ marginBottom: 8 }}
                      />
                      <div style={{ maxHeight: 230, overflowY: "auto", border: "1px solid var(--color-border)", borderRadius: 8, padding: "4px 10px" }}>
                        {visibleCandidates.map(kandidat => (
                          <label key={kandidat.id} style={{ display: "flex", gap: 8, alignItems: "flex-start", padding: "8px 0", borderBottom: "1px solid var(--color-border)", cursor: "pointer", fontSize: 12 }}>
                            <input
                              type="checkbox"
                              checked={selectedIds.includes(String(kandidat.id))}
                              onChange={e => handleToggleTransaction(mutasi, kandidat, e.target.checked)}
                            />
                            <span>
                              <strong>{kandidat.nomor_transaksi}</strong> • {formatDate(kandidat.tanggal_belanja)} • {kandidat.supplier_nama || "Tanpa supplier"} • Total {formatRupiah(kandidat.total)}
                              {kandidat.nominal_sama && <> • <strong style={{ color: "#047857" }}>Nominal sama</strong></>}
                              {kandidat.selisih_tanggal_hari === 0 && <> • <strong style={{ color: "#047857" }}>Tanggal sama</strong></>}
                              {kandidat.selisih_tanggal_hari !== 0 && kandidat.selisih_tanggal_hari != null && <> • Selisih tanggal {Math.abs(kandidat.selisih_tanggal_hari)} hari</>}
                              {kandidat.sudah_lunas && <> • Sudah lunas; nominal rekonsiliasi {formatRupiah(kandidat.nominal_rekonsiliasi)}</>}
                              {!kandidat.sudah_lunas && kandidat.sisa_belum_dibayar != null && <> • Sisa {formatRupiah(kandidat.sisa_belum_dibayar)}</>}
                              {kandidat.alokasi_perlu_diperiksa && (
                                <span style={{ display: "block", color: "#b91c1c", marginTop: 3 }}>
                                  Riwayat alokasi lama belum lengkap; sisa pembayaran perlu diperiksa.
                                </span>
                              )}
                              {kandidat.penerima_cocok && (
                                <span style={{ display: "block", color: kandidat.alias_terkonfirmasi ? "#047857" : "#92400e", marginTop: 3 }}>
                                  Alias penerima cocok: {kandidat.alias_penerima}
                                  {kandidat.alias_terkonfirmasi ? " (terkonfirmasi)" : " (saran)"}
                                </span>
                              )}
                            </span>
                          </label>
                        ))}
                        {!visibleCandidates.length && (
                          <div style={{ padding: 10, fontSize: 12, color: "var(--color-muted)" }}>
                            {search
                              ? "Tidak ada transaksi yang cocok dengan pencarian."
                              : "Tidak ada kecocokan BLJ yang kuat. Cari berdasarkan supplier, nomor BLJ, atau item untuk memeriksa manual."}
                          </div>
                        )}
                      </div>
                      {selectedCandidates.length > 0 && (
                        <div style={{ marginTop: 8, padding: 10, border: "1px solid var(--color-border)", borderRadius: 8 }}>
                          <div style={{ fontSize: 12, color: "var(--color-muted)", marginBottom: 8 }}>
                            {selectedCandidates.length} transaksi dipilih • Total sisa BLJ {formatRupiah(selectedTotal)}.
                            {" "}Isi nominal mutasi yang dialokasikan ke setiap BLJ; sisa dihitung dari semua alokasi transfer.
                          </div>
                          {selectedCandidates.map(candidate => (
                            <label key={`allocation-${candidate.id}`} style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, fontSize: 12, marginTop: 6 }}>
                              <span>
                                {candidate.nomor_transaksi} •
                                {candidate.sudah_lunas
                                  ? ` Sudah lunas; nominal rekonsiliasi ${formatRupiah(candidate.nominal_rekonsiliasi)}`
                                  : ` Sisa ${candidate.sisa_belum_dibayar == null ? "belum diketahui" : formatRupiah(candidate.sisa_belum_dibayar)}`}
                              </span>
                              <input
                                aria-label={`Alokasi pembayaran ${candidate.nomor_transaksi}`}
                                className="form-control"
                                type="number"
                                min="0"
                                max={mutasi.jumlah}
                                step="0.01"
                                value={selectedAllocations[mutasi.id]?.[String(candidate.id)] ?? ""}
                                onChange={event => setSelectedAllocations(previous => ({
                                  ...previous,
                                  [mutasi.id]: {
                                    ...(previous[mutasi.id] || {}),
                                    [String(candidate.id)]: event.target.value,
                                  },
                                }))}
                                style={{ maxWidth: 180 }}
                              />
                            </label>
                          ))}
                          <div style={{ fontSize: 12, marginTop: 8 }}>
                            Total alokasi {formatRupiah(sumCents(Object.values(selectedAllocations[mutasi.id] || {})) / 100)}
                          </div>
                        </div>
                      )}
                      {selectedCandidate && (
                        <div style={{ fontSize: 12, color: "var(--color-muted)", marginTop: 5 }}>
                          Nilai transaksi {formatRupiah(selectedCandidate.total)}; kemiripan item {selectedCandidate.kemiripan_item}% dan lokasi PO {selectedCandidate.kemiripan_lokasi_po}%; kemiripan nama supplier {selectedCandidate.kemiripan_nama}%; nomor transaksi {selectedCandidate.nomor_referensi_cocok ? "ditemukan" : "tidak ditemukan"} dan nomor PO {selectedCandidate.nomor_po_cocok ? "ditemukan" : "tidak ditemukan"} di deskripsi mutasi.
                          {selectedCandidate.item_terkait?.length > 0 && (
                            <> Item/PO terkait: {selectedCandidate.item_terkait.slice(0, 3).map(item => `${item.nama_item}${item.nomor_po ? ` (${item.nomor_po})` : ""}${item.dapur ? ` - ${item.dapur}` : ""}`).join("; ")}.</>
                          )}
                              {selectedCandidate.item_detail?.length > 0 && (
                                <div style={{ marginTop: 6 }}>
                                  Rincian item:
                                  {selectedCandidate.item_detail.map((item, index) => (
                                    <div key={index}>
                                      • {item.nama_item}: {item.qty} {item.satuan || ""} × {formatRupiah(item.harga_satuan)} = {formatRupiah(item.subtotal)}
                                      {item.alokasi?.length > 0
                                        ? ` (PO: ${item.alokasi.map(a => `${a.nomor_po || "-"} ${a.tanggal_po ? `- ${formatDate(a.tanggal_po)}` : ""}`).join("; ")})`
                                        : ""}
                                    </div>
                                  ))}
                                </div>
                              )}
                              {selectedCandidate.nominal_per_po?.length > 0 && (
                                <div style={{ marginTop: 6 }}>
                                  Nominal per PO: {selectedCandidate.nominal_per_po.map(po => `${po.nomor_po || "-"} (${po.tanggal_po ? formatDate(po.tanggal_po) : "-"}): ${formatRupiah(po.subtotal)}`).join("; ")}.
                                </div>
                              )}
                          {" "}Pastikan item dan nominal sesuai sebelum mencocokkan.
                        </div>
                      )}
                      {!hasRelevantTransaction && !search && (
                        <div style={{ fontSize: 12, color: "#b91c1c", marginTop: 5 }}>Belum ada transaksi dengan kecocokan kuat. Periksa referensi PO minggu ini atau cari transaksi berdasarkan supplier, nomor, maupun item.</div>
                      )}
                      {(visiblePOCandidates.length > 0 || (search && searchResult?.query === search)) && (
                        <div style={{ marginTop: 14, padding: 12, background: "#fffbeb", border: "1px solid #fde68a", borderRadius: 8 }}>
                          <strong style={{ fontSize: 13 }}>PO periode ini ({visiblePOCandidates.length})</strong>
                          <div style={{ fontSize: 12, color: "var(--color-muted)", margin: "4px 0 8px" }}>
                            Pilih PO dari supplier yang benar. Jika nota belum dicatat, sistem mengonfirmasi transaksi estimasi dari PO; jika sudah dicatat, sistem memakai transaksi aktual yang ada. Pembayaran mutasi dicatat ke hutang supplier, dan sisanya tetap terbuka bila transfer kurang.
                          </div>
                          {mutasi.kombinasi_po_nominal_pas?.length > 0 && (
                            <div style={{ marginBottom: 8, padding: 8, background: "#f0fdf4", border: "1px solid #bbf7d0", borderRadius: 6 }}>
                              <strong style={{ fontSize: 12 }}>Kombinasi estimasi PO dengan nominal pas</strong>
                              <div style={{ fontSize: 11, color: "var(--color-muted)", margin: "3px 0 6px" }}>
                                Hanya PO dari supplier yang sama. Periksa nota; estimasi belum berarti pembelian aktual.
                              </div>
                              {mutasi.kombinasi_po_nominal_pas.map((combination, index) => (
                                <button
                                  key={`${mutasi.id}:po-combination:${index}`}
                                  type="button"
                                  className="btn btn-ghost btn-sm"
                                  style={{ margin: "0 6px 6px 0" }}
                                  onClick={() => handleApplyPOCombination(mutasi.id, combination)}
                                >
                                  {combination.map(item => (
                                    visiblePOCandidates.find(po => po.po_id === item.po_id && po.supplier_id === item.supplier_id)?.nomor_po || item.po_id
                                  )).join(" + ")}
                                </button>
                              ))}
                            </div>
                          )}
                          <div style={{ maxHeight: 260, overflowY: "auto" }}>
                            {visiblePOCandidates.map(po => {
                              const key = `${po.po_id}:${po.supplier_id}`;
                              return (
                                <label key={key} style={{ display: "flex", gap: 8, alignItems: "flex-start", padding: "8px 0", borderTop: "1px solid #f1f5f9", cursor: "pointer", fontSize: 12 }}>
                                  <input
                                    type="checkbox"
                                    checked={selectedPOIds.includes(key)}
                                    disabled={selectedPOSupplierIds.length > 0 && !selectedPOSupplierIds.includes(String(po.supplier_id))}
                                    onChange={event => setSelectedPOs(previous => ({
                                      ...previous,
                                      [mutasi.id]: event.target.checked
                                        ? [...(previous[mutasi.id] || []), key]
                                        : (previous[mutasi.id] || []).filter(id => id !== key),
                                    }))}
                                  />
                                  <span>
                                    <strong>{po.supplier_nama}</strong> • {po.nomor_po} • {formatDate(po.tanggal_po)} • {po.dapur} • Status {po.status}
                                    {po.penerima_cocok && (
                                      <div style={{ color: po.alias_terkonfirmasi ? "#047857" : "#92400e", marginTop: 2 }}>
                                        Alias penerima cocok: {po.alias_penerima}{po.alias_terkonfirmasi ? " (terkonfirmasi)" : " (saran)"}
                                      </div>
                                    )}
                                    <div style={{ color: "var(--color-muted)", marginTop: 2 }}>
                                      {po.items.map(item => `${item.nama_item}: ${item.qty} ${item.satuan || ""}`).join("; ")}
                                    </div>
                                    <div style={{ fontWeight: 700, marginTop: 2 }}>
                                      Estimasi supplier PO {formatRupiah(po.total_estimasi)}
                                    </div>
                                  </span>
                                </label>
                              );
                            })}
                            {!visiblePOCandidates.length && (
                              <div style={{ padding: 10, fontSize: 12, color: "var(--color-muted)" }}>
                                Tidak ditemukan PO untuk supplier atau kata kunci ini pada periode terpilih.
                              </div>
                            )}
                          </div>
                          {selectedPOIds.length > 0 && (
                            <div style={{ fontSize: 12, marginTop: 8, color: "var(--color-muted)" }}>
                              {selectedPOIds.length} referensi PO dipilih • Estimasi gabungan {formatRupiah(
                                visiblePOCandidates
                                  .filter(po => selectedPOIds.includes(`${po.po_id}:${po.supplier_id}`))
                                  .reduce((total, po) => total + Number(po.total_estimasi || 0), 0)
                              )} • Bandingkan dengan transfer {formatRupiah(mutasi.jumlah)}.
                            </div>
                          )}
                          <button
                            className="btn btn-primary btn-sm"
                            style={{ marginTop: 8 }}
                            disabled={!selectedPOIds.length}
                            onClick={() => handleMatchPO(mutasi.id)}
                          >
                            Cocokkan PO & catat pembayaran
                          </button>
                        </div>
                      )}
                      {(visibleInvoiceCandidates.length > 0 || (search && searchResult?.query === search)) && (
                        <div style={{ marginTop: 14, padding: 12, background: "#eff6ff", border: "1px solid #bfdbfe", borderRadius: 8 }}>
                          <strong style={{ fontSize: 13 }}>Invoice periode ini ({visibleInvoiceCandidates.length})</strong>
                          <div style={{ fontSize: 12, color: "var(--color-muted)", margin: "4px 0 8px" }}>
                            Kandidat pencocokan invoice berdasarkan nomor invoice, supplier, item, tanggal, dan nominal.
                          </div>
                          <div style={{ maxHeight: 260, overflowY: "auto" }}>
                            {visibleInvoiceCandidates.map(invoice => {
                              const key = `${invoice.invoice_id}:${invoice.supplier_id}`;
                              return (
                                <label key={key} style={{ display: "flex", gap: 8, alignItems: "flex-start", padding: "8px 0", borderTop: "1px solid #dbeafe", cursor: "pointer", fontSize: 12 }}>
                                  <input
                                    type="checkbox"
                                    checked={(selectedInvoices[mutasi.id] || []).includes(key)}
                                    onChange={event => setSelectedInvoices(previous => ({
                                      ...previous,
                                      [mutasi.id]: event.target.checked
                                        ? [...(previous[mutasi.id] || []), key]
                                        : (previous[mutasi.id] || []).filter(id => id !== key),
                                    }))}
                                  />
                                  <span>
                                    <strong>{invoice.supplier_nama}</strong> • {invoice.nomor_invoice} • {formatDate(invoice.tanggal_invoice)} • {invoice.dapur || "-"}
                                    <div style={{ color: "var(--color-muted)", marginTop: 2 }}>
                                      {invoice.items.map(item => `${item.nama_item}: ${item.qty} ${item.satuan || ""}`).join("; ")}
                                    </div>
                                    <div style={{ fontWeight: 700, marginTop: 2 }}>
                                      Total tagihan invoice {formatRupiah(invoice.total)} (informasi saja, bukan nilai beli item)
                                    </div>
                                  </span>
                                </label>
                              );
                            })}
                            {!visibleInvoiceCandidates.length && (
                              <div style={{ padding: 10, fontSize: 12, color: "var(--color-muted)" }}>
                                Tidak ditemukan invoice untuk supplier atau kata kunci ini pada periode terpilih.
                              </div>
                            )}
                          </div>
                          <button
                            className="btn btn-primary btn-sm"
                            style={{ marginTop: 8 }}
                            disabled={!(selectedInvoices[mutasi.id] || []).length}
                            onClick={() => handleMatchInvoice(mutasi.id)}
                          >
                            Cocokkan invoice & catat pembayaran
                          </button>
                        </div>
                      )}
                    </div>
                    <button className="btn btn-primary" disabled={!selectedIds.length} onClick={() => handleMatch(mutasi.id)}>Cocokkan</button>
                    {mutasi.status_final === "perlu_tindak_lanjut" && (
                      <div style={{ flex: "1 1 100%", marginTop: 4, padding: 12, border: "1px solid var(--color-border)", borderRadius: 8 }}>
                        <strong style={{ fontSize: 13 }}>Klasifikasikan jika bukan pembelian</strong>
                        {mutasi.saran_klasifikasi && (
                          <div style={{ fontSize: 12, color: "#92400e", marginTop: 4 }}>
                            Saran aturan “{mutasi.saran_klasifikasi.keyword}” — tetap perlu persetujuan.
                          </div>
                        )}
                        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(200px, 1fr))", gap: 8, alignItems: "end", marginTop: 8 }}>
                          <div>
                            <label className="form-label" htmlFor={`classification-${mutasi.id}`}>Kategori</label>
                            <select
                              id={`classification-${mutasi.id}`}
                              className="form-control"
                              value={classificationDraft[mutasi.id]?.kategori ?? mutasi.saran_klasifikasi?.kategori ?? ""}
                              onChange={event => setClassificationDraft(previous => ({
                                ...previous,
                                [mutasi.id]: { ...(previous[mutasi.id] || {}), kategori: event.target.value },
                              }))}
                            >
                              <option value="">Pilih kategori</option>
                              {classificationCategories.map(category => (
                                <option key={category.value} value={category.value}>{category.label}</option>
                              ))}
                            </select>
                          </div>
                          <div>
                            <label className="form-label" htmlFor={`classification-note-${mutasi.id}`}>Alasan</label>
                            <input
                              id={`classification-note-${mutasi.id}`}
                              className="form-control"
                              value={classificationDraft[mutasi.id]?.catatan || ""}
                              onChange={event => setClassificationDraft(previous => ({
                                ...previous,
                                [mutasi.id]: { ...(previous[mutasi.id] || {}), catatan: event.target.value },
                              }))}
                              placeholder="Contoh: biaya administrasi bank"
                            />
                          </div>
                          <button type="button" className="btn btn-ghost" onClick={() => handleClassify(mutasi)}>
                            Konfirmasi non-pembelian
                          </button>
                        </div>
                      </div>
                    )}
                  </div>
                )}
                <div style={{ marginTop: 10, paddingTop: 8, borderTop: "1px solid var(--color-border)" }}>
                  <button
                    type="button"
                    className="btn btn-ghost btn-sm"
                    aria-expanded={Boolean(visibleAudit[mutasi.id])}
                    aria-controls={`audit-${mutasi.id}`}
                    onClick={() => handleToggleAudit(mutasi.id)}
                  >
                    {visibleAudit[mutasi.id] ? "Tutup riwayat audit" : "Lihat riwayat audit"}
                  </button>
                  {visibleAudit[mutasi.id] && (
                    <div id={`audit-${mutasi.id}`} style={{ marginTop: 8, display: "grid", gap: 6 }}>
                      {auditLoading[mutasi.id] ? (
                        <div style={{ fontSize: 12, color: "var(--color-muted)" }}>Memuat riwayat audit...</div>
                      ) : (auditEntries[mutasi.id] || []).length === 0 ? (
                        <div style={{ fontSize: 12, color: "var(--color-muted)" }}>Belum ada tindakan audit untuk mutasi ini.</div>
                      ) : auditEntries[mutasi.id].map(entry => (
                        <div key={entry.id} style={{ padding: 8, borderRadius: 6, background: "var(--color-background)", fontSize: 12 }}>
                          <strong>{auditActionLabels[entry.action] || entry.action}</strong>
                          {" "}• {auditSourceLabels[entry.source] || entry.source}
                          {" "}• {entry.actor_name || (entry.actor_id ? `Pengguna tidak tersedia (#${entry.actor_id})` : "Sistem")}
                          {" "}• {formatDateTime(entry.created_at)}
                          {entry.jumlah != null && <div>Nominal mutasi: {formatRupiah(entry.jumlah)}</div>}
                          {entry.details?.catatan_selisih && <div>Catatan selisih: {entry.details.catatan_selisih}</div>}
                          {entry.details?.kategori && <div>Kategori: {entry.details.kategori} • {entry.details.catatan}</div>}
                          {entry.details?.transaksi_ids?.length > 0 && <div>BLJ: {entry.details.transaksi_ids.join(", ")}</div>}
                          {Object.keys(entry.details || {}).length > 0 && (
                            <details style={{ marginTop: 5 }}>
                              <summary style={{ cursor: "pointer" }}>Rincian lengkap tindakan</summary>
                              <pre style={{ margin: "6px 0 0", whiteSpace: "pre-wrap", overflowWrap: "anywhere", fontSize: 11 }}>
                                {JSON.stringify(entry.details, null, 2)}
                              </pre>
                            </details>
                          )}
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
