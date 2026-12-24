import { Fragment, useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { rekonsiliasiKasApi, supplierApi } from "@/lib/api";
import { formatRupiah } from "@/components/Layout";
import { getLocalDateString, getSundaySaturdayRange, shiftDateByWeeks } from "@/lib/weekRange";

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
  import_mutasi: "Impor rekening koran",
  backfill_allocation: "Melengkapi alokasi lama",
  undo_allocation_backfill: "Membatalkan pelengkapan alokasi",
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

const supplierMemoryKindLabels = {
  recipient: "Penerima",
  item: "Barang",
  location: "Lokasi",
  po_day: "Tanggal/nomor PO",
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
  const [pendingTransfers, setPendingTransfers] = useState([]);
  const [pendingTransferLoading, setPendingTransferLoading] = useState(true);
  const [activeTab, setActiveTab] = useState("perlu_tindakan");
  const [selectedMutasiId, setSelectedMutasiId] = useState(null);
  const [groupBySupplier, setGroupBySupplier] = useState(false);
  const [loading, setLoading] = useState(true);
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [importWarnings, setImportWarnings] = useState([]);
  const [rekeningKey, setRekeningKey] = useState("");
  const [pendingImport, setPendingImport] = useState(null);
  const [legacyAllocationReview, setLegacyAllocationReview] = useState(null);
  const [legacyAllocationSelection, setLegacyAllocationSelection] = useState({});
  const [legacyAllocationLoading, setLegacyAllocationLoading] = useState(false);
  const [legacyAllocationAuditIds, setLegacyAllocationAuditIds] = useState([]);
  const [showAliasManager, setShowAliasManager] = useState(false);
  const [supplierAliases, setSupplierAliases] = useState([]);
  const [activeSuppliers, setActiveSuppliers] = useState([]);
  const [aliasForm, setAliasForm] = useState({
    alias: "",
    supplier_id: "",
    bank_key: "",
    memory_kind: "recipient",
    meaning: "",
  });
  const [aliasHistoryPreview, setAliasHistoryPreview] = useState(null);
  const [selectedAliasHistoryKeys, setSelectedAliasHistoryKeys] = useState([]);
  const [contextHistoryPreview, setContextHistoryPreview] = useState(null);
  const [selectedContextMemories, setSelectedContextMemories] = useState({});
  const [recipientParsePreview, setRecipientParsePreview] = useState(null);
  const [selectedRecipientParseIds, setSelectedRecipientParseIds] = useState([]);
  const [recipientParseAuditIds, setRecipientParseAuditIds] = useState([]);
  const [aliasAuditEntries, setAliasAuditEntries] = useState({});
  const [editingAliasId, setEditingAliasId] = useState(null);
  const [aliasEditForm, setAliasEditForm] = useState({});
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
  const [searchText, setSearchText] = useState("");
  const [flowFilter, setFlowFilter] = useState("");
  const [amountFilter, setAmountFilter] = useState({ min: "", max: "" });
  const [period, setPeriod] = useState(
    () => getSundaySaturdayRange(getLocalDateString()) || { start: "", end: "" },
  );
  const [selected, setSelected] = useState({});
  const [selectedAllocations, setSelectedAllocations] = useState({});
  const [selectedPOs, setSelectedPOs] = useState({});
  const [selectedInvoices, setSelectedInvoices] = useState({});
  const [candidateSearch, setCandidateSearch] = useState({});
  const [searchedCandidates, setSearchedCandidates] = useState({});
  const [suggestions, setSuggestions] = useState({});
  const [suggestionLoading, setSuggestionLoading] = useState({});
  const [selectedInvoiceSuggestion, setSelectedInvoiceSuggestion] = useState({});
  const [roundingTolerance, setRoundingTolerance] = useState("10");
  const [certainMatchesPreview, setCertainMatchesPreview] = useState(null);
  const [certainMatchAuditIds, setCertainMatchAuditIds] = useState([]);
  const invalidDateRange = Boolean(
    !period.start || !period.end || period.start > period.end,
  );
  const invalidAmountRange = Boolean(
    amountFilter.min !== ""
    && amountFilter.max !== ""
    && Number(amountFilter.min) > Number(amountFilter.max)
  );
  const toleranceValue = Math.max(0, Number(roundingTolerance) || 0);
  const visibleMutasis = useMemo(() => {
    const terms = searchText.trim().toLocaleLowerCase("id").split(/\s+/).filter(Boolean);
    const minAmount = amountFilter.min === "" ? null : Number(amountFilter.min);
    const maxAmount = amountFilter.max === "" ? null : Number(amountFilter.max);
    if (invalidDateRange || invalidAmountRange) return [];
    const tabbedMutasis = mutasis.filter(mutasi => {
      const hasSuggestions = (mutasi.kandidat || []).some(candidate => (
        candidate.sisa_belum_dibayar > 0
        && !candidate.alokasi_perlu_diperiksa
        && Math.abs(Number(candidate.selisih_nominal ?? (candidate.nominal_sama ? 0 : Infinity))) <= toleranceValue
        && (
          candidate.penerima_cocok
          || candidate.nomor_referensi_cocok
          || candidate.nomor_po_cocok
          || candidate.kemiripan_nama >= 65
          || candidate.kemiripan_item >= 70
          || candidate.kemiripan_lokasi_po >= 85
          || candidate.nominal_sama
        )
      )) || (mutasi.po_kandidat || []).some(candidate => (
        Math.abs(Number(candidate.selisih_nominal ?? Infinity)) <= toleranceValue
        && (candidate.penerima_cocok || candidate.kemiripan_supplier >= 65)
      ));
      if (activeTab === "kas_keluar") return mutasi.jenis === "debit";
      if (activeTab === "semua_tindak_lanjut") return mutasi.status_final === "perlu_tindak_lanjut";
      if (activeTab === "perlu_tindakan") {
        return mutasi.status_final === "perlu_tindak_lanjut" && !hasSuggestions;
      }
      if (activeTab === "saran") {
        return mutasi.status_final === "perlu_tindak_lanjut" && hasSuggestions;
      }
      if (activeTab === "cocok") {
        return ["cocok_blj", "cocok_po", "cocok_invoice", "non_pembelian"].includes(mutasi.status_final);
      }
      return mutasi.status_final === "arus_masuk";
    });
    const filtered = tabbedMutasis.filter(mutasi => {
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
    if (!groupBySupplier) {
      return filtered.sort((left, right) => (
        right.tanggal.localeCompare(left.tanggal)
        || left.id - right.id
      ));
    }
    return filtered.sort((left, right) => (
      (left.penerima_bank || left.deskripsi).localeCompare(
        right.penerima_bank || right.deskripsi,
        "id",
      )
      || right.tanggal.localeCompare(left.tanggal)
      || left.id - right.id
    ));
  }, [
    activeTab,
    amountFilter,
    flowFilter,
    groupBySupplier,
    invalidAmountRange,
    invalidDateRange,
    mutasis,
    searchText,
    toleranceValue,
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
  const persenCocok = weeklyTotals.jumlahDebit
    ? Math.round((jumlahCocok / weeklyTotals.jumlahDebit) * 100)
    : 0;
  const jumlahSisaBLJ = unmatchedTransactions.length;
  const nominalSisaBLJ = unmatchedTransactions.reduce(
    (total, transaction) => total + Number(transaction.sisa_belum_dibayar || 0),
    0,
  );
  const handlePeriodChange = (key, value) => {
    const nextPeriod = { ...period, [key]: value };
    const isValid = Boolean(
      nextPeriod.start && nextPeriod.end && nextPeriod.start <= nextPeriod.end,
    );
    setLoading(isValid);
    setUnmatchedLoading(isValid);
    setPeriod(nextPeriod);
  };

  const handleWeekShortcut = (weeksFromCurrent) => {
    const currentWeek = getSundaySaturdayRange(getLocalDateString());
    if (!currentWeek) return;
    const selectedWeek = getSundaySaturdayRange(period.start) || currentWeek;
    const anchor = weeksFromCurrent === 0 ? currentWeek.start : selectedWeek.start;
    const start = shiftDateByWeeks(anchor, weeksFromCurrent);
    const nextPeriod = getSundaySaturdayRange(start);
    if (!nextPeriod) return;
    setLoading(true);
    setUnmatchedLoading(true);
    setPeriod(nextPeriod);
  };

  const handleResetFilters = () => {
    setLoading(true);
    setUnmatchedLoading(true);
    setActiveTab("perlu_tindakan");
    setSearchText("");
    setFlowFilter("");
    setAmountFilter({ min: "", max: "" });
    setPeriod(getSundaySaturdayRange(getLocalDateString()) || { start: "", end: "" });
  };

  const load = useCallback(async () => {
    if (invalidDateRange) return;
    setLoading(true);
    try {
      const params = {};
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
  }, [invalidDateRange, period]);

  useEffect(() => {
    if (invalidDateRange) return undefined;
    let active = true;
    const params = {};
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
  }, [invalidDateRange, period]);

  useEffect(() => {
    let active = true;
    if (invalidDateRange) {
      return undefined;
    }
    Promise.resolve().then(() => {
      if (active) setPendingTransferLoading(true);
    });
    rekonsiliasiKasApi.transfersWithoutNote({
      tanggal_mulai: period.start,
      tanggal_selesai: period.end,
    })
      .then(response => {
        if (!active) return;
        setPendingTransfers(response.data.items || []);
      })
      .catch(requestError => {
        if (active) setError(requestError.response?.data?.detail || "Gagal memuat transfer yang belum menjadi nota.");
      })
      .finally(() => {
        if (active) setPendingTransferLoading(false);
      });
    return () => { active = false; };
  }, [invalidDateRange, period]);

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
    if (!rekeningKey.trim()) {
      setError("Isi kode rekening yang konsisten sebelum membuat pratinjau.");
      event.target.value = "";
      return;
    }
    setUploading(true);
    setError("");
    setMessage("");
    setImportWarnings([]);
    setPendingImport(null);
    try {
      const formData = new FormData();
      formData.append("file", file);
      formData.append("rekening_key", rekeningKey.trim());
      const response = await rekonsiliasiKasApi.importPreview(formData);
      setPendingImport({ file, ...response.data });
      setImportWarnings([
        ...(response.data.peringatan_integritas || []),
        ...(response.data.kesalahan || []),
      ]);
      if (response.data.gagal_dibaca > 0) {
        setMessage(`${response.data.gagal_dibaca} baris tidak terbaca; impor dibatalkan demi keamanan.`);
      } else {
        setMessage(
          `Pratinjau: ${response.data.baru} baru, ${response.data.duplikat} duplikat, `
          + `${response.data.duplikat_lama_perlu_tinjauan} kemungkinan cocok dengan data lama yang perlu ditinjau.`
        );
      }
    } catch (e) {
      setError(e.response?.data?.detail || "Gagal membaca pratinjau file mutasi.");
    } finally {
      setUploading(false);
      event.target.value = "";
    }
  };

  const handleConfirmImport = async () => {
    if (!pendingImport?.dapat_diimpor || !pendingImport.token) return;
    setUploading(true);
    setError("");
    try {
      const formData = new FormData();
      formData.append("file", pendingImport.file);
      formData.append("rekening_key", rekeningKey.trim());
      formData.append("preview_token", pendingImport.token);
      const response = await rekonsiliasiKasApi.import(formData);
      const report = response.data;
      setMessage(
        `${report.total_mutasi} baris terbaca; ${report.baris_digabung} baris pecahan digabung; `
        + `${report.diimpor} mutasi baru; ${report.duplikat_dilewati} duplikat dilewati; `
        + `${report.duplikat_lama_perlu_tinjauan} baris lama perlu tinjauan; `
        + `${report.identitas_tidak_lengkap} baris tanpa saldo akhir dilewati; `
        + `debit ${formatRupiah(report.total_debit)} dan kredit ${formatRupiah(report.total_kredit)}; `
        + `${report.cocok_otomatis} transaksi dicocokkan otomatis.`
      );
      setImportWarnings(report.peringatan_integritas || []);
      setPendingImport(null);
      await load();
    } catch (e) {
      setError(e.response?.data?.detail || "Gagal mengimpor file mutasi.");
    } finally {
      setUploading(false);
    }
  };

  const loadLegacyAllocationReview = async () => {
    setLegacyAllocationLoading(true);
    setError("");
    try {
      const response = await rekonsiliasiKasApi.allocationBackfillPreview();
      setLegacyAllocationReview(response.data);
      setLegacyAllocationSelection({});
    } catch (e) {
      setError(e.response?.data?.detail || "Gagal memuat tinjauan alokasi lama.");
    } finally {
      setLegacyAllocationLoading(false);
    }
  };

  const handleApplyLegacyAllocations = async () => {
    const items = Object.entries(legacyAllocationSelection)
      .filter(([, selected]) => selected)
      .map(([key]) => {
        const [mutasi_kas_id, transaksi_belanja_id] = key.split(":").map(Number);
        const candidate = legacyAllocationReview?.items?.find(
          row => row.mutasi_kas_id === mutasi_kas_id
            && row.transaksi_belanja_id === transaksi_belanja_id
        );
        return candidate ? {
          mutasi_kas_id,
          transaksi_belanja_id,
          jumlah_dialokasikan: candidate.jumlah_dialokasikan,
        } : null;
      })
      .filter(Boolean);
    if (!items.length) return;
    if (!confirm(
      `${items.length} alokasi akan diisi berdasarkan bukti yang ditampilkan dan dicatat di audit. `
      + "Perubahan dapat dibatalkan dari daftar audit. Lanjutkan?"
    )) return;
    setLegacyAllocationLoading(true);
    setError("");
    try {
      const response = await rekonsiliasiKasApi.allocationBackfillApply({ items });
      setMessage(response.data.message);
      setLegacyAllocationAuditIds(response.data.audit_ids || []);
      setAuditEntries({});
      setVisibleAudit({});
      await loadLegacyAllocationReview();
    } catch (e) {
      setError(e.response?.data?.detail || "Gagal menyimpan koreksi alokasi.");
      setLegacyAllocationLoading(false);
    }
  };

  const handleUndoLegacyAllocation = async (auditId) => {
    if (!confirm("Batalkan koreksi alokasi ini? Nilai akan kembali menjadi tidak diketahui.")) return;
    setLegacyAllocationLoading(true);
    setError("");
    try {
      const response = await rekonsiliasiKasApi.allocationBackfillUndo(auditId);
      setMessage(response.data.message);
      setLegacyAllocationAuditIds(previous => previous.filter(id => id !== auditId));
      setAuditEntries({});
      setVisibleAudit({});
      await loadLegacyAllocationReview();
    } catch (e) {
      setError(e.response?.data?.detail || "Gagal membatalkan koreksi alokasi.");
      setLegacyAllocationLoading(false);
    }
  };

  const handleAutoMatch = async () => {
    setError("");
    setMessage("");
    try {
      const response = await rekonsiliasiKasApi.certainMatchesPreview({
        tanggal_mulai: period.start,
        tanggal_selesai: period.end,
        toleransi_rupiah: Number(roundingTolerance) || 0,
      });
      setCertainMatchesPreview(response.data);
    } catch (e) {
      setError(e.response?.data?.detail || "Gagal menghitung saran Pasti.");
    }
  };

  const handleConfirmAllCertain = async () => {
    const mutationIds = certainMatchesPreview?.items?.map(item => item.mutasi_id) || [];
    if (!mutationIds.length) return;
    if (!confirm(
      `Konfirmasi ${mutationIds.length} saran Pasti? Setiap mutasi hanya memiliki satu kandidat penerima yang cocok dan perubahan akan tercatat di audit.`
    )) return;
    setError("");
    try {
      const response = await rekonsiliasiKasApi.certainMatchesConfirm({
        tanggal_mulai: period.start,
        tanggal_selesai: period.end,
        toleransi_rupiah: Number(roundingTolerance) || 0,
        mutasi_ids: mutationIds,
      });
      setCertainMatchAuditIds(response.data.audit_ids || []);
      focusNextMutasi(mutationIds[mutationIds.length - 1]);
      setCertainMatchesPreview(null);
      setMessage(response.data.message);
      await load();
    } catch (e) {
      setError(e.response?.data?.detail || "Gagal mengonfirmasi saran Pasti.");
    }
  };

  const handleUndoCertainMatches = async () => {
    if (!certainMatchAuditIds.length) return;
    if (!confirm(
      `Batalkan ${certainMatchAuditIds.length} pencocokan Pasti terbaru? Riwayat audit tetap disimpan.`
    )) return;
    setError("");
    try {
      const response = await rekonsiliasiKasApi.certainMatchesUndo({
        audit_ids: certainMatchAuditIds,
      });
      setCertainMatchAuditIds([]);
      setMessage(response.data.message);
      await load();
    } catch (e) {
      setError(e.response?.data?.detail || "Gagal membatalkan pencocokan Pasti.");
    }
  };

  const handleCreateAlias = async (event) => {
    event.preventDefault();
    setError("");
    try {
      await rekonsiliasiKasApi.createSupplierAlias({
        alias: aliasForm.alias,
        supplier_id: Number(aliasForm.supplier_id),
        bank_key: aliasForm.bank_key,
        memory_kind: aliasForm.memory_kind,
        meaning: aliasForm.meaning,
      });
      const response = await rekonsiliasiKasApi.supplierAliases();
      setSupplierAliases(response.data);
      setAliasForm({
        alias: "",
        supplier_id: "",
        bank_key: "",
        memory_kind: "recipient",
        meaning: "",
      });
    } catch (e) {
      setError(e.response?.data?.detail || "Gagal menyimpan alias supplier.");
    }
  };

  const handleSaveAliasEdit = async (aliasId) => {
    setError("");
    try {
      await rekonsiliasiKasApi.updateSupplierAlias(aliasId, {
        alias: aliasEditForm.alias,
        supplier_id: Number(aliasEditForm.supplier_id),
        bank_key: aliasEditForm.bank_key,
        memory_kind: aliasEditForm.memory_kind,
        meaning: aliasEditForm.meaning,
      });
      const response = await rekonsiliasiKasApi.supplierAliases();
      setSupplierAliases(response.data);
      setEditingAliasId(null);
    } catch (e) {
      setError(e.response?.data?.detail || "Gagal mengubah memori supplier.");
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

  const handleToggleAliasActive = async (alias) => {
    setError("");
    try {
      await rekonsiliasiKasApi.updateSupplierAlias(alias.id, {
        is_active: !alias.is_active,
      });
      const response = await rekonsiliasiKasApi.supplierAliases();
      setSupplierAliases(response.data);
    } catch (e) {
      setError(e.response?.data?.detail || "Gagal mengubah status memori.");
    }
  };

  const handleLoadAliasAudit = async (aliasId) => {
    try {
      const response = await rekonsiliasiKasApi.supplierAliasAudit(aliasId);
      setAliasAuditEntries(previous => ({ ...previous, [aliasId]: response.data }));
    } catch (e) {
      setError(e.response?.data?.detail || "Gagal memuat riwayat memori.");
    }
  };

  const handlePreviewAliasHistory = async () => {
    setError("");
    try {
      const response = await rekonsiliasiKasApi.supplierAliasHistoryPreview();
      setAliasHistoryPreview(response.data);
      setSelectedAliasHistoryKeys(
        response.data.items.filter(item => !item.already_active).map(item => item.key),
      );
    } catch (e) {
      setError(e.response?.data?.detail || "Gagal meninjau memori dari riwayat.");
    }
  };

  const handleActivateAliasHistory = async () => {
    if (!selectedAliasHistoryKeys.length) return;
    if (!confirm(`Aktifkan ${selectedAliasHistoryKeys.length} memori penerima terpilih dari riwayat pencocokan?`)) return;
    setError("");
    try {
      await rekonsiliasiKasApi.activateSupplierAliasHistory(selectedAliasHistoryKeys);
      setAliasHistoryPreview(null);
      const response = await rekonsiliasiKasApi.supplierAliases();
      setSupplierAliases(response.data);
      setMessage("Memori dari riwayat yang dipilih sudah diaktifkan.");
    } catch (e) {
      setError(e.response?.data?.detail || "Gagal mengaktifkan memori riwayat.");
    }
  };

  const handlePreviewContextHistory = async () => {
    setError("");
    try {
      const response = await rekonsiliasiKasApi.supplierContextHistoryPreview();
      setContextHistoryPreview(response.data);
      setSelectedContextMemories({});
    } catch (e) {
      setError(e.response?.data?.detail || "Gagal meninjau kata konteks dari riwayat.");
    }
  };

  const handleActivateContextHistory = async () => {
    const memories = Object.entries(selectedContextMemories)
      .filter(([, value]) => value.selected && value.memory_kind !== "unclassified")
      .map(([key, value]) => ({
        key,
        memory_kind: value.memory_kind,
        meaning: value.meaning,
      }));
    if (!memories.length) return;
    if (!confirm(`Aktifkan ${memories.length} memori kata/konteks terpilih?`)) return;
    setError("");
    try {
      await rekonsiliasiKasApi.activateSupplierContextHistory(memories);
      setContextHistoryPreview(null);
      const response = await rekonsiliasiKasApi.supplierAliases();
      setSupplierAliases(response.data);
      setMessage("Memori konteks yang dipilih sudah diaktifkan.");
    } catch (e) {
      setError(e.response?.data?.detail || "Gagal mengaktifkan memori konteks.");
    }
  };

  const handlePreviewRecipientParse = async () => {
    setError("");
    try {
      const response = await rekonsiliasiKasApi.recipientParsePreview({
        tanggal_mulai: period.start,
        tanggal_selesai: period.end,
      });
      setRecipientParsePreview(response.data);
      setSelectedRecipientParseIds(
        response.data.items.filter(item => item.berubah).map(item => item.mutasi_id),
      );
    } catch (e) {
      setError(e.response?.data?.detail || "Gagal meninjau pembacaan nama penerima lama.");
    }
  };

  const handleApplyRecipientParse = async () => {
    if (!selectedRecipientParseIds.length) return;
    if (!confirm(`Simpan pembacaan penerima baru untuk ${selectedRecipientParseIds.length} mutasi belum cocok? Perubahan tercatat di audit.`)) return;
    setError("");
    try {
      const response = await rekonsiliasiKasApi.applyRecipientParse(selectedRecipientParseIds);
      setRecipientParseAuditIds(response.data.audit_ids || []);
      setRecipientParsePreview(null);
      setMessage(`${response.data.updated} nama penerima diperbarui.`);
      await load();
    } catch (e) {
      setError(e.response?.data?.detail || "Gagal menerapkan pembacaan penerima.");
    }
  };

  const handleUndoRecipientParse = async () => {
    if (!recipientParseAuditIds.length) return;
    if (!confirm("Batalkan pembaruan pembacaan penerima terakhir?")) return;
    setError("");
    try {
      await rekonsiliasiKasApi.undoRecipientParse(recipientParseAuditIds);
      setRecipientParseAuditIds([]);
      setMessage("Pembaruan pembacaan penerima dibatalkan.");
      await load();
    } catch (e) {
      setError(e.response?.data?.detail || "Gagal membatalkan pembacaan penerima.");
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

  const focusNextMutasi = useCallback((mutasiId) => {
    const currentIndex = visibleMutasis.findIndex(item => item.id === mutasiId);
    const next = visibleMutasis[currentIndex + 1];
    setSelectedMutasiId(next?.id || null);
  }, [visibleMutasis]);

  const handleMatch = useCallback(async (mutasiId) => {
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
      const difference = amountDifferenceCents / 100;
      const tolerance = Number(roundingTolerance) || 0;
      note = window.prompt(
        `Alokasi ${formatRupiah(allocatedTotalCents / 100)} berbeda ${formatRupiah(difference)} dari mutasi. `
        + `${difference <= tolerance ? "Selisih dalam toleransi pembulatan Anda. " : ""}`
        + "Catatan selisih tetap dicatat; isi alasan:",
        "",
      )?.trim() || "";
      if (!note) {
        setError("Catatan selisih wajib diisi untuk setiap selisih nominal.");
        return;
      }
    }
    const aliasSupplierIds = [...new Set(selectedCandidates.map(item => item.supplier_id).filter(Boolean))];
    const aliasSupplierName = selectedCandidates.find(item => item.supplier_id === aliasSupplierIds[0])?.supplier_nama;
    const simpanAlias = Boolean(
      mutasi.penerima_bank
      && aliasSupplierIds.length === 1
      && window.confirm(
        `Ingat ${mutasi.penerima_bank} sebagai ${aliasSupplierName || "supplier terpilih"}${mutasi.bank_tujuan_key ? ` (${mutasi.bank_tujuan_key})` : ""}?`
      )
    );
    setError("");
    setMessage("");
    try {
      await rekonsiliasiKasApi.match(mutasiId, {
        alokasi_transaksi: transaksiIds.map(id => ({
          transaksi_belanja_id: Number(id),
          jumlah_dialokasikan: Number(selectedAllocations[mutasiId]?.[id] || 0),
        })),
        catatan_selisih: note,
        simpan_alias_penerima: simpanAlias,
      });
      setMessage("Mutasi kas berhasil dicocokkan dengan transaksi belanja.");
      focusNextMutasi(mutasiId);
      await load();
    } catch (e) {
      setError(e.response?.data?.detail || "Gagal mencocokkan transaksi.");
    }
  }, [focusNextMutasi, load, mutasis, roundingTolerance, searchedCandidates, selected, selectedAllocations]);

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
      focusNextMutasi(mutasiId);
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
    const aliasSupplierName = candidates.find(item =>
      selectedIds.includes(`${item.po_id}:${item.supplier_id}`)
    )?.supplier_nama;
    const simpanAlias = Boolean(
      mutasi?.penerima_bank
      && window.confirm(`Ingat ${mutasi.penerima_bank} sebagai ${aliasSupplierName || "supplier terpilih"}${mutasi.bank_tujuan_key ? ` (${mutasi.bank_tujuan_key})` : ""}?`)
    );
    setError("");
    setMessage("");
    try {
      const response = await rekonsiliasiKasApi.matchPO(mutasiId, pos, simpanAlias);
      setMessage(
        `${response.data.transaksi_dikonfirmasi.length} transaksi PO dikonfirmasi; pembayaran ${formatRupiah(response.data.jumlah_dibayar)} dicatat.`
      );
      focusNextMutasi(mutasiId);
      await load();
    } catch (e) {
      setError(e.response?.data?.detail || "Gagal mencocokkan mutasi dengan PO.");
    }
  };

  const handleMatchInvoice = async (mutasiId) => {
    const mutasi = mutasis.find(item => item.id === mutasiId);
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
    const aliasSupplierName = invoices.find(item =>
      selectedIds.includes(`${item.invoice_id}:${item.supplier_id}`)
    )?.supplier_nama;
    const simpanAlias = Boolean(
      mutasi?.penerima_bank
      && window.confirm(`Ingat ${mutasi.penerima_bank} sebagai ${aliasSupplierName || "supplier terpilih"}${mutasi.bank_tujuan_key ? ` (${mutasi.bank_tujuan_key})` : ""}?`)
    );
    setError("");
    setMessage("");
    try {
      const response = await rekonsiliasiKasApi.matchInvoice(mutasiId, selections, simpanAlias);
      setMessage(`Invoice dicocokkan; pembayaran ${formatRupiah(response.data.jumlah_dibayar)} dicatat.`);
      focusNextMutasi(mutasiId);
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

  useEffect(() => {
    const onKeyDown = event => {
      const target = event.target;
      const isHTMLElement = target instanceof HTMLElement;
      const isEditing = isHTMLElement
        && (target.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName));
      const isInteractive = isHTMLElement && Boolean(target.closest("button, a, input, textarea, select"));
      if (event.key === "/" && !isEditing) {
        event.preventDefault();
        document.getElementById("reconciliation-search")?.focus();
        return;
      }
      if (isInteractive) return;
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        const currentIndex = visibleMutasis.findIndex(item => item.id === selectedMutasiId);
        const nextIndex = selectedMutasiId == null
          ? 0
          : Math.max(0, Math.min(visibleMutasis.length - 1, currentIndex + (event.key === "ArrowDown" ? 1 : -1)));
        setSelectedMutasiId(visibleMutasis[nextIndex]?.id || null);
      } else if (event.key === "Enter" && selectedMutasiId != null) {
        event.preventDefault();
        handleMatch(selectedMutasiId);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [handleMatch, selectedMutasiId, visibleMutasis]);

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
        <div style={{ marginBottom: 14 }}>
          <div>
            <h2 style={{ fontSize: 16, margin: "0 0 4px" }}>Ringkasan periode rekonsiliasi</h2>
            <div style={{ fontSize: 12, color: "var(--color-muted)" }}>
              Ringkasan kas dan daftar mutasi mengikuti satu periode tanggal yang dipilih di filter.
            </div>
          </div>
        </div>
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(150px, 1fr))", gap: 10 }}>
          {[
            { label: "Kas keluar", value: formatRupiah(weeklyTotals.debit), color: "#dc2626", tab: "kas_keluar" },
            { label: "Kas masuk", value: formatRupiah(weeklyTotals.kredit), color: "#047857", tab: "arus_masuk" },
            { label: "Cocok", value: `${persenCocok}% • ${jumlahCocok} dari ${weeklyTotals.jumlahDebit}`, color: "#047857", tab: "cocok" },
            { label: "Sisa tindak lanjut", value: `${weeklyTotals.jumlahBelumCocok} mutasi • ${formatRupiah(weeklyTotals.nominalBelumCocok)}`, color: weeklyTotals.jumlahBelumCocok ? "#b91c1c" : "#047857", tab: "semua_tindak_lanjut" },
          ].map(item => (
            <button
              type="button"
              key={item.label}
              onClick={() => setActiveTab(item.tab)}
              style={{ textAlign: "left", border: "1px solid var(--color-border)", borderRadius: 10, padding: 12, background: "var(--color-background)", cursor: "pointer", minWidth: 0 }}
            >
              <span style={{ display: "block", fontSize: 11, color: "var(--color-muted)" }}>{item.label}</span>
              <strong style={{ display: "block", marginTop: 5, color: item.color, fontSize: 15 }}>{item.value}</strong>
            </button>
          ))}
        </div>
      </div>

      {error && <div className="alert alert-error" style={{ marginBottom: 12 }} onClick={() => setError("")}>{error} ✕</div>}
      {message && <div className="alert alert-success" style={{ marginBottom: 12 }} onClick={() => setMessage("")}>✓ {message} ✕</div>}
      {certainMatchAuditIds.length > 0 && (
        <div className="alert alert-success" style={{ marginBottom: 12, display: "flex", justifyContent: "space-between", gap: 12, flexWrap: "wrap" }}>
          <span>Pencocokan Pasti tersimpan di audit. Pembatalan tersedia sampai data terkait berubah.</span>
          <button type="button" className="btn btn-ghost" onClick={handleUndoCertainMatches}>Batalkan konfirmasi</button>
        </div>
      )}
      {certainMatchesPreview && (
        <div role="dialog" aria-modal="true" aria-labelledby="certain-match-title" className="card" style={{ marginBottom: 14, padding: 16, border: "2px solid #047857" }}>
          <div style={{ display: "flex", justifyContent: "space-between", gap: 12, alignItems: "flex-start", flexWrap: "wrap" }}>
            <div>
              <h2 id="certain-match-title" style={{ margin: "0 0 6px", fontSize: 17 }}>Pratinjau saran Pasti</h2>
              <div style={{ color: "var(--color-muted)", fontSize: 13 }}>
                {certainMatchesPreview.jumlah} mutasi memenuhi aturan penerima tunggal dan nominal sesuai toleransi. Belum ada perubahan yang disimpan.
              </div>
            </div>
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
              <button type="button" className="btn btn-primary" onClick={handleConfirmAllCertain} disabled={!certainMatchesPreview.items?.length}>
                Konfirmasi semua yang Pasti
              </button>
              <button type="button" className="btn btn-ghost" onClick={() => setCertainMatchesPreview(null)}>Tutup</button>
            </div>
          </div>
          {!!certainMatchesPreview.items?.length && (
            <div style={{ maxHeight: 300, overflow: "auto", marginTop: 12 }}>
              <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 13 }}>
                <thead><tr>
                  <th style={{ textAlign: "left", padding: 7 }}>Tanggal / penerima</th>
                  <th style={{ textAlign: "left", padding: 7 }}>BLJ / supplier</th>
                  <th style={{ textAlign: "right", padding: 7 }}>Mutasi</th>
                  <th style={{ textAlign: "right", padding: 7 }}>Alokasi</th>
                  <th style={{ textAlign: "left", padding: 7 }}>Alasan</th>
                </tr></thead>
                <tbody>{certainMatchesPreview.items.map(item => (
                  <tr key={item.mutasi_id} style={{ borderTop: "1px solid var(--color-border)" }}>
                    <td style={{ padding: 7 }}>{formatDate(item.tanggal)} · {item.penerima}</td>
                    <td style={{ padding: 7 }}>{item.nomor_transaksi} · {item.supplier_nama}</td>
                    <td style={{ padding: 7, textAlign: "right" }}>{formatRupiah(item.nominal_mutasi)}</td>
                    <td style={{ padding: 7, textAlign: "right" }}>{formatRupiah(item.nominal_alokasi)}{item.selisih ? ` · selisih ${formatRupiah(item.selisih)}` : ""}</td>
                    <td style={{ padding: 7 }}>{item.alasan}</td>
                  </tr>
                ))}</tbody>
              </table>
            </div>
          )}
        </div>
      )}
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
          <label htmlFor="rekening-key" style={{ fontSize: 13 }}>Kode rekening</label>
          <input
            id="rekening-key"
            type="text"
            value={rekeningKey}
            onChange={event => setRekeningKey(event.target.value)}
            placeholder="Contoh: BCA-1234 (jangan nomor lengkap)"
            maxLength={100}
            disabled={uploading || !!pendingImport}
            style={{ minWidth: 220 }}
          />
          <input id="mutasi-file" type="file" accept=".xlsx,.pdf,application/pdf" onChange={handleImport} disabled={uploading} />
          <label htmlFor="rounding-tolerance" style={{ fontSize: 13 }}>Toleransi pembulatan (Rp)</label>
          <input
            id="rounding-tolerance"
            type="number"
            min="0"
            max="100000"
            value={roundingTolerance}
            onChange={event => setRoundingTolerance(event.target.value)}
            style={{ width: 110 }}
          />
          <button className="btn btn-ghost" onClick={handleAutoMatch} disabled={uploading || invalidDateRange}>Pratinjau saran Pasti</button>
          {uploading && <span style={{ fontSize: 13, color: "var(--color-muted)" }}>Membaca dan memeriksa file...</span>}
        </div>
        <div style={{ fontSize: 12, color: "var(--color-muted)", marginTop: 8 }}>
          Pratinjau menghitung transaksi baru, duplikat, dan baris yang gagal dibaca sebelum impor. Gunakan kode rekening yang sama untuk rekening yang sama; identitas transaksi memakai kode rekening, tanggal, arah, nominal, dan saldo akhir. Debit dan kredit dibaca dari semua sheet Excel atau halaman PDF berbasis teks. PDF hasil scan belum didukung.
        </div>
        {pendingImport && (
          <div style={{ marginTop: 14, padding: 14, borderRadius: 8, background: "var(--color-bg-secondary, #f8fafc)", border: "1px solid var(--color-border, #e2e8f0)" }}>
            <strong>Pratinjau impor</strong>
            <div style={{ display: "flex", gap: 18, flexWrap: "wrap", marginTop: 8, fontSize: 13 }}>
              <span>Baru: <strong>{pendingImport.baru}</strong></span>
              <span>Duplikat: <strong>{pendingImport.duplikat}</strong></span>
              <span>Perlu tinjauan (rekening lama): <strong>{pendingImport.duplikat_lama_perlu_tinjauan}</strong></span>
              <span>Identitas tanpa saldo akhir: <strong>{pendingImport.identitas_tidak_lengkap}</strong></span>
              <span>Gagal dibaca: <strong>{pendingImport.gagal_dibaca}</strong></span>
            </div>
            {pendingImport.baris?.length > 0 && (
              <ul style={{ margin: "8px 0", paddingLeft: 20, fontSize: 12 }}>
                {pendingImport.baris.slice(0, 5).map((row, index) => (
                  <li key={`${row.tanggal}-${index}`}>
                    {row.tanggal} · {row.status} · {row.keterangan || "Tanpa keterangan"} · {formatRupiah(row.jumlah)}
                  </li>
                ))}
                {pendingImport.baris.length > 5 && <li>dan {pendingImport.baris.length - 5} baris lainnya</li>}
              </ul>
            )}
            {pendingImport.duplikat_lama_perlu_tinjauan > 0 && (
              <p style={{ margin: "8px 0", fontSize: 12, color: "#92400e" }}>
                Baris yang mungkin cocok dengan data lama tanpa kode rekening dilewati sementara; periksa laporan sebelum mengimpor ulang.
              </p>
            )}
            {pendingImport.identitas_tidak_lengkap > 0 && (
              <p style={{ margin: "8px 0", fontSize: 12, color: "#92400e" }}>
                Baris tanpa saldo akhir tidak disimpan karena identitas unik rekening koran tidak dapat dipastikan.
              </p>
            )}
            <div style={{ display: "flex", gap: 8, marginTop: 10 }}>
              <button
                className="btn btn-primary"
                onClick={handleConfirmImport}
                disabled={uploading || !pendingImport.dapat_diimpor || !pendingImport.token || pendingImport.baru === 0}
              >
                Konfirmasi impor {pendingImport.baru} mutasi baru
              </button>
              <button className="btn btn-ghost" onClick={() => setPendingImport(null)} disabled={uploading}>
                Batal
              </button>
            </div>
          </div>
        )}
      </div>

      <details className="card" style={{ marginBottom: 16, padding: 14 }}>
        <summary style={{ cursor: "pointer", fontWeight: 700 }}>Tinjau alokasi lama yang belum diketahui</summary>
        <p style={{ fontSize: 12, color: "var(--color-muted)" }}>
          Pratinjau ini tidak mengubah data. Hanya saran dengan bukti kuat yang dapat dipilih; setiap koreksi dicatat dan dapat dibatalkan.
        </p>
        <button
          type="button"
          className="btn btn-ghost"
          onClick={loadLegacyAllocationReview}
          disabled={legacyAllocationLoading}
        >
          {legacyAllocationLoading ? "Memuat..." : "Muat pratinjau alokasi"}
        </button>
        {legacyAllocationReview && (
          <div style={{ marginTop: 12 }}>
            <div style={{ fontSize: 13, marginBottom: 8 }}>
              Alokasi tidak diketahui: <strong>{legacyAllocationReview.unknown_count}</strong>
              {" · "}Saran berbukti: <strong>{legacyAllocationReview.suggested_count}</strong>
              {" · "}Perlu tinjauan: <strong>{legacyAllocationReview.unknown_count - legacyAllocationReview.suggested_count}</strong>
            </div>
            {legacyAllocationReview.explicit_overallocations?.transaksi_belanja?.length > 0 && (
              <div role="alert" style={{ margin: "8px 0", color: "#991b1b", fontSize: 12 }}>
                BLJ dengan alokasi tercatat melebihi total: {legacyAllocationReview.explicit_overallocations.transaksi_belanja.length}
                <ul style={{ margin: "4px 0", paddingLeft: 20 }}>
                  {legacyAllocationReview.explicit_overallocations.transaksi_belanja.slice(0, 10).map(item => (
                    <li key={item.transaksi_belanja_id}>
                      {item.nomor_transaksi}: {formatRupiah(item.alokasi_tercatat)} dialokasikan dari {formatRupiah(item.total_blj)}
                    </li>
                  ))}
                </ul>
              </div>
            )}
            {legacyAllocationReview.explicit_overallocations?.mutasi_kas?.length > 0 && (
              <div role="alert" style={{ margin: "8px 0", color: "#991b1b", fontSize: 12 }}>
                Mutasi dengan alokasi tercatat melebihi nominal transfer: {legacyAllocationReview.explicit_overallocations.mutasi_kas.length}
                <ul style={{ margin: "4px 0", paddingLeft: 20 }}>
                  {legacyAllocationReview.explicit_overallocations.mutasi_kas.slice(0, 10).map(item => (
                    <li key={item.mutasi_kas_id}>
                      Mutasi #{item.mutasi_kas_id}: {formatRupiah(item.alokasi_tercatat)} dialokasikan dari {formatRupiah(item.nominal_mutasi)}
                    </li>
                  ))}
                </ul>
              </div>
            )}
            <div style={{ maxHeight: 360, overflow: "auto", border: "1px solid var(--color-border)", borderRadius: 8 }}>
              {legacyAllocationReview.items.map(item => {
                const key = `${item.mutasi_kas_id}:${item.transaksi_belanja_id}`;
                return (
                  <label key={key} style={{ display: "flex", gap: 8, padding: 9, borderBottom: "1px solid var(--color-border)", fontSize: 12 }}>
                    <input
                      type="checkbox"
                      checked={!!legacyAllocationSelection[key]}
                      disabled={item.status !== "saran" || legacyAllocationLoading}
                      onChange={event => setLegacyAllocationSelection(previous => ({
                        ...previous,
                        [key]: event.target.checked,
                      }))}
                    />
                    <span>
                      Mutasi #{item.mutasi_kas_id} · {item.nomor_transaksi} ·{" "}
                      {item.status === "saran" ? formatRupiah(item.jumlah_dialokasikan) : "Perlu tinjauan"}{" "}
                      — {item.dasar}
                    </span>
                  </label>
                );
              })}
              {legacyAllocationReview.items.length === 0 && (
                <div style={{ padding: 9, fontSize: 12 }}>Tidak ada tautan dengan alokasi yang belum diketahui.</div>
              )}
            </div>
            <button
              type="button"
              className="btn btn-primary"
              style={{ marginTop: 10 }}
              onClick={handleApplyLegacyAllocations}
              disabled={legacyAllocationLoading || !Object.values(legacyAllocationSelection).some(Boolean)}
            >
              Simpan saran terpilih dengan audit
            </button>
          </div>
        )}
        {legacyAllocationAuditIds.length > 0 && (
          <div style={{ marginTop: 12, fontSize: 12 }}>
            <strong>Koreksi terbaru (dapat dibatalkan):</strong>
            {legacyAllocationAuditIds.map(auditId => (
              <button
                type="button"
                key={auditId}
                className="btn btn-ghost"
                style={{ marginLeft: 8 }}
                onClick={() => handleUndoLegacyAllocation(auditId)}
                disabled={legacyAllocationLoading}
              >
                Batalkan audit #{auditId}
              </button>
            ))}
          </div>
        )}
      </details>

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
              <div style={{ flex: "1 1 150px" }}>
                <label className="form-label" htmlFor="supplier-alias-bank">Bank tujuan / BIC</label>
                <input
                  id="supplier-alias-bank"
                  className="form-control"
                  value={aliasForm.bank_key}
                  onChange={event => setAliasForm(previous => ({ ...previous, bank_key: event.target.value }))}
                  placeholder="BCA / BNINIDJA"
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
              <div style={{ flex: "1 1 160px" }}>
                <label className="form-label" htmlFor="supplier-alias-kind">Arti memori</label>
                <select
                  id="supplier-alias-kind"
                  className="form-control"
                  value={aliasForm.memory_kind}
                  onChange={event => setAliasForm(previous => ({ ...previous, memory_kind: event.target.value }))}
                >
                  {Object.entries(supplierMemoryKindLabels).map(([value, label]) => (
                    <option key={value} value={value}>{label}</option>
                  ))}
                </select>
              </div>
              <div style={{ flex: "1 1 180px" }}>
                <label className="form-label" htmlFor="supplier-alias-meaning">Keterangan arti</label>
                <input
                  id="supplier-alias-meaning"
                  className="form-control"
                  value={aliasForm.meaning}
                  onChange={event => setAliasForm(previous => ({ ...previous, meaning: event.target.value }))}
                  placeholder="Mis. barang / lokasi Bangodua"
                />
              </div>
              <button type="submit" className="btn btn-primary">Simpan alias manual</button>
            </form>
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginBottom: 12 }}>
              <button type="button" className="btn btn-ghost" onClick={handlePreviewAliasHistory}>
                Tinjau memori dari pencocokan lama
              </button>
              <button type="button" className="btn btn-ghost" onClick={handlePreviewContextHistory}>
                Tinjau kata barang/lokasi/kode
              </button>
              <button type="button" className="btn btn-ghost" onClick={handlePreviewRecipientParse} disabled={!period.start || !period.end}>
                Pratinjau nama mutasi lama
              </button>
              {recipientParseAuditIds.length > 0 && (
                <button type="button" className="btn btn-ghost" onClick={handleUndoRecipientParse}>
                  Batalkan pembaruan nama
                </button>
              )}
            </div>
            {aliasHistoryPreview && (
              <div style={{ padding: 10, border: "1px solid var(--color-border)", borderRadius: 8, marginBottom: 12 }}>
                <div style={{ display: "flex", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
                  <strong>Pratinjau penerima dari pencocokan terkonfirmasi · {aliasHistoryPreview.jumlah} relasi</strong>
                  <button type="button" className="btn btn-primary btn-sm" disabled={!selectedAliasHistoryKeys.length} onClick={handleActivateAliasHistory}>
                    Aktifkan yang dipilih ({selectedAliasHistoryKeys.length})
                  </button>
                </div>
                <div style={{ maxHeight: 220, overflow: "auto", marginTop: 8 }}>
                  {aliasHistoryPreview.items.map(item => (
                    <label key={item.key} style={{ display: "flex", gap: 8, padding: "7px 0", borderTop: "1px solid var(--color-border)", fontSize: 12 }}>
                      <input
                        type="checkbox"
                        checked={selectedAliasHistoryKeys.includes(item.key)}
                        onChange={event => setSelectedAliasHistoryKeys(previous => event.target.checked
                          ? [...previous, item.key]
                          : previous.filter(key => key !== item.key))}
                      />
                      <span>
                        <strong>{item.alias}</strong> ({item.bank}) → <strong>{item.supplier_nama}</strong>
                        {" "}· {item.confirmation_count} konfirmasi
                        {item.already_exists && (item.already_active ? " · sudah aktif" : " · sudah ada, nonaktif")}
                        {item.examples?.[0] && <span style={{ display: "block", color: "var(--color-muted)" }}>
                          Contoh: {formatDate(item.examples[0].tanggal)} · {formatRupiah(item.examples[0].jumlah)} · mutasi #{item.examples[0].mutasi_id}
                        </span>}
                      </span>
                    </label>
                  ))}
                </div>
              </div>
            )}
            {contextHistoryPreview && (
              <div style={{ padding: 10, border: "1px solid var(--color-border)", borderRadius: 8, marginBottom: 12 }}>
                <div style={{ display: "flex", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
                  <strong>Pratinjau kata dari riwayat · {contextHistoryPreview.jumlah} kandidat</strong>
                  <button
                    type="button"
                    className="btn btn-primary btn-sm"
                    disabled={!Object.values(selectedContextMemories).some(value => value.selected && value.memory_kind !== "unclassified")}
                    onClick={handleActivateContextHistory}
                  >
                    Aktifkan arti terpilih
                  </button>
                </div>
                <div style={{ maxHeight: 260, overflow: "auto", marginTop: 8 }}>
                  {contextHistoryPreview.items.map(item => {
                    const selectedMemory = selectedContextMemories[item.key] || {
                      selected: false,
                      memory_kind: item.suggested_kind,
                      meaning: item.suggested_meaning,
                    };
                    return (
                      <div key={item.key} style={{ display: "grid", gridTemplateColumns: "auto minmax(100px, 1fr) minmax(140px, 1fr) minmax(150px, 1.5fr)", gap: 8, alignItems: "center", padding: "7px 0", borderTop: "1px solid var(--color-border)", fontSize: 12 }}>
                        <input
                          type="checkbox"
                          aria-label={`Pilih kata ${item.alias}`}
                          checked={selectedMemory.selected}
                          onChange={event => setSelectedContextMemories(previous => ({
                            ...previous,
                            [item.key]: { ...selectedMemory, selected: event.target.checked },
                          }))}
                        />
                        <span><strong>{item.alias}</strong> → {item.supplier_nama} · {item.frequency}x</span>
                        <select
                          className="form-control"
                          value={selectedMemory.memory_kind}
                          onChange={event => setSelectedContextMemories(previous => ({
                            ...previous,
                            [item.key]: { ...selectedMemory, memory_kind: event.target.value },
                          }))}
                        >
                          <option value="unclassified">Belum diklasifikasikan</option>
                          <option value="item">Barang</option>
                          <option value="location">Lokasi</option>
                          <option value="po_day">Tanggal/nomor PO</option>
                        </select>
                        <input
                          className="form-control"
                          value={selectedMemory.meaning}
                          onChange={event => setSelectedContextMemories(previous => ({
                            ...previous,
                            [item.key]: { ...selectedMemory, meaning: event.target.value },
                          }))}
                          aria-label={`Arti kata ${item.alias}`}
                        />
                      </div>
                    );
                  })}
                </div>
              </div>
            )}
            {recipientParsePreview && (
              <div style={{ padding: 10, border: "1px solid var(--color-border)", borderRadius: 8, marginBottom: 12 }}>
                <div style={{ display: "flex", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
                  <strong>Pratinjau nama mutasi belum cocok · {recipientParsePreview.jumlah} baris</strong>
                  <button type="button" className="btn btn-primary btn-sm" disabled={!selectedRecipientParseIds.length} onClick={handleApplyRecipientParse}>
                    Simpan koreksi terpilih ({selectedRecipientParseIds.length})
                  </button>
                </div>
                <div style={{ maxHeight: 220, overflow: "auto", marginTop: 8 }}>
                  {recipientParsePreview.items.filter(item => item.berubah).map(item => (
                    <label key={item.mutasi_id} style={{ display: "flex", gap: 8, padding: "7px 0", borderTop: "1px solid var(--color-border)", fontSize: 12 }}>
                      <input
                        type="checkbox"
                        checked={selectedRecipientParseIds.includes(item.mutasi_id)}
                        onChange={event => setSelectedRecipientParseIds(previous => event.target.checked
                          ? [...previous, item.mutasi_id]
                          : previous.filter(id => id !== item.mutasi_id))}
                      />
                      <span>
                        #{item.mutasi_id} · {formatDate(item.tanggal)} · {formatRupiah(item.jumlah)}:
                        {" "}<s>{item.penerima_lama || "—"}</s> → <strong>{item.penerima_baru || "Tidak terbaca"}</strong>
                        {" "}({item.bank_key || "bank tidak terbaca"})
                      </span>
                    </label>
                  ))}
                </div>
              </div>
            )}
            {supplierAliases.length === 0 ? (
              <div style={{ fontSize: 12, color: "var(--color-muted)" }}>Belum ada alias penerima.</div>
            ) : (
              <div style={{ display: "grid", gap: 8 }}>
                {supplierAliases.map(alias => {
                  const isEditing = editingAliasId === alias.id;
                  return (
                    <div
                      key={alias.id}
                      style={{ borderTop: "1px solid var(--color-border)", paddingTop: 8 }}
                    >
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
                        <span style={{ fontSize: 13, opacity: alias.is_active ? 1 : 0.62 }}>
                          <strong>{alias.alias}</strong>
                          {" "}({supplierMemoryKindLabels[alias.memory_kind] || alias.memory_kind})
                          {alias.meaning && ` · ${alias.meaning}`}
                          {" "}→ {alias.supplier_nama}
                          {" "}• {alias.bank || "Semua bank"}
                          {" "}• {alias.source === "manual" ? "manual" : `dipelajari ${alias.confirmation_count}x`}
                          {" "}• {alias.is_confirmed ? "terkonfirmasi" : "saran"}
                          {" "}• {alias.is_active ? "aktif" : "nonaktif"}
                          <span style={{ display: "block", color: "var(--color-muted)", fontSize: 11, marginTop: 2 }}>
                            Dibuat {alias.created_by_name || "pengguna tidak tersedia"} · {formatDateTime(alias.created_at)}
                            {alias.updated_at && <> · Diubah {alias.updated_by_name || "pengguna tidak tersedia"} · {formatDateTime(alias.updated_at)}</>}
                          </span>
                        </span>
                        <span style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                          <button
                            type="button"
                            className="btn btn-ghost btn-sm"
                            onClick={() => {
                              setEditingAliasId(isEditing ? null : alias.id);
                              setAliasEditForm({
                                alias: alias.alias,
                                supplier_id: String(alias.supplier_id),
                                bank_key: alias.bank_key || "",
                                memory_kind: alias.memory_kind || "recipient",
                                meaning: alias.meaning || "",
                              });
                            }}
                          >
                            {isEditing ? "Tutup edit" : "Ubah"}
                          </button>
                          <button type="button" className="btn btn-ghost btn-sm" onClick={() => handleToggleAliasActive(alias)}>
                            {alias.is_active ? "Nonaktifkan" : "Aktifkan"}
                          </button>
                          <button type="button" className="btn btn-ghost btn-sm" onClick={() => handleToggleAliasLock(alias)}>
                            {alias.is_locked ? "Lepas kunci" : "Kunci"}
                          </button>
                          <button type="button" className="btn btn-ghost btn-sm" onClick={() => handleDeleteAlias(alias.id)}>
                            Hapus
                          </button>
                        </span>
                      </div>
                      {isEditing && (
                        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(160px, 1fr))", gap: 8, marginTop: 8 }}>
                          <input className="form-control" value={aliasEditForm.alias} aria-label="Nama memori" onChange={event => setAliasEditForm(previous => ({ ...previous, alias: event.target.value }))} />
                          <select className="form-control" value={aliasEditForm.supplier_id} aria-label="Supplier memori" onChange={event => setAliasEditForm(previous => ({ ...previous, supplier_id: event.target.value }))}>
                            {activeSuppliers.map(supplier => <option key={supplier.id} value={supplier.id}>{supplier.nama}</option>)}
                          </select>
                          <input className="form-control" value={aliasEditForm.bank_key} aria-label="Bank memori" placeholder="BIC / bank" onChange={event => setAliasEditForm(previous => ({ ...previous, bank_key: event.target.value }))} />
                          <select className="form-control" value={aliasEditForm.memory_kind} aria-label="Jenis memori" onChange={event => setAliasEditForm(previous => ({ ...previous, memory_kind: event.target.value }))}>
                            {Object.entries(supplierMemoryKindLabels).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                          </select>
                          <input className="form-control" value={aliasEditForm.meaning} aria-label="Arti memori" placeholder="Arti/keterangan" onChange={event => setAliasEditForm(previous => ({ ...previous, meaning: event.target.value }))} />
                          <button type="button" className="btn btn-primary btn-sm" onClick={() => handleSaveAliasEdit(alias.id)}>Simpan perubahan</button>
                        </div>
                      )}
                      <details style={{ marginTop: 6, fontSize: 12 }} onToggle={event => {
                        if (event.currentTarget.open && !aliasAuditEntries[alias.id]) handleLoadAliasAudit(alias.id);
                      }}>
                        <summary style={{ cursor: "pointer" }}>Riwayat perubahan</summary>
                        {(aliasAuditEntries[alias.id] || []).map(entry => (
                          <div key={entry.id} style={{ borderTop: "1px solid var(--color-border)", padding: "5px 0" }}>
                            {entry.action} · {entry.actor_name || "pengguna tidak tersedia"} · {formatDateTime(entry.created_at)}
                            <details><summary>Rincian</summary><pre style={{ whiteSpace: "pre-wrap" }}>{JSON.stringify(entry.details, null, 2)}</pre></details>
                          </div>
                        ))}
                      </details>
                    </div>
                  );
                })}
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
        <div role="tablist" aria-label="Status rekonsiliasi" style={{ display: "flex", gap: 6, overflowX: "auto", marginBottom: 14 }}>
          {[
            ["perlu_tindakan", "Perlu Tindakan"],
            ["saran", "Saran Siap Konfirmasi"],
            ["cocok", "Sudah Cocok"],
            ["arus_masuk", "Kas Masuk"],
          ].map(([value, label]) => (
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === value}
              key={value}
              onClick={() => setActiveTab(value)}
              className={activeTab === value ? "btn btn-primary" : "btn btn-ghost"}
              style={{ whiteSpace: "nowrap" }}
            >
              {label}
            </button>
          ))}
        </div>
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(190px, 1fr))", gap: 10, alignItems: "end" }}>
          <div style={{ gridColumn: "1 / -1" }}>
            <label className="form-label">Periode rekonsiliasi</label>
            <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(170px, 1fr))", gap: 8, alignItems: "center" }}>
              <input
                type="date"
                aria-label="Tanggal mulai periode"
                className="form-control"
                value={period.start}
                onChange={event => handlePeriodChange("start", event.target.value)}
              />
              <input
                type="date"
                aria-label="Tanggal akhir periode"
                className="form-control"
                value={period.end}
                onChange={event => handlePeriodChange("end", event.target.value)}
              />
              <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                <button type="button" className="btn btn-ghost btn-sm" onClick={() => handleWeekShortcut(-1)}>
                  ‹ Minggu sebelumnya
                </button>
                <button type="button" className="btn btn-ghost btn-sm" onClick={() => handleWeekShortcut(0)}>
                  Minggu ini
                </button>
                <button type="button" className="btn btn-ghost btn-sm" onClick={() => handleWeekShortcut(1)}>
                  Minggu berikutnya ›
                </button>
              </div>
            </div>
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
              {!period.start || !period.end
                ? "Pilih tanggal mulai dan tanggal akhir untuk menampilkan periode."
                : "Tanggal mulai harus sama dengan atau sebelum tanggal akhir."}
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
      ) : (
        <>
          <div className="card" style={{ padding: 0, overflow: "hidden" }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 10, padding: 12, flexWrap: "wrap" }}>
              <strong>{visibleMutasis.length} transaksi</strong>
              <label style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 12 }}>
                <input
                  type="checkbox"
                  checked={groupBySupplier}
                  onChange={event => setGroupBySupplier(event.target.checked)}
                />
                Kelompokkan per penerima
              </label>
            </div>
            {visibleMutasis.length === 0 ? (
              <div style={{ textAlign: "center", padding: 36, color: "var(--color-muted)" }}>
                Tidak ada mutasi pada tab atau filter ini.
              </div>
            ) : (
              <div style={{ overflowX: "auto" }}>
                <table className="reconciliation-table" style={{ width: "100%", borderCollapse: "collapse", fontSize: 13, minWidth: 720 }}>
                  <thead>
                    <tr style={{ textAlign: "left", borderBottom: "1px solid var(--color-border)" }}>
                      <th style={{ padding: 10 }}>Tanggal</th>
                      <th style={{ padding: 10 }}>Penerima</th>
                      <th style={{ padding: 10 }}>Keterangan</th>
                      <th style={{ padding: 10, textAlign: "right" }}>Nominal</th>
                      <th style={{ padding: 10 }}>Status</th>
                      <th style={{ padding: 10 }}>Aksi</th>
                    </tr>
                  </thead>
                  <tbody>
                    {visibleMutasis.map((mutasi, index) => {
                      const recipient = mutasi.penerima_bank || mutasi.deskripsi || "Penerima tidak terbaca";
                      const memorySuggestions = mutasi.supplier_saran_memori || [];
                      const hasSuggestion = (mutasi.kandidat || []).some(candidate => (
                        candidate.sisa_belum_dibayar > 0
                        && !candidate.alokasi_perlu_diperiksa
                        && Math.abs(Number(candidate.selisih_nominal ?? (candidate.nominal_sama ? 0 : Infinity))) <= toleranceValue
                        && (
                          candidate.penerima_cocok
                          || candidate.nomor_referensi_cocok
                          || candidate.nomor_po_cocok
                          || candidate.kemiripan_nama >= 65
                          || candidate.kemiripan_item >= 70
                          || candidate.kemiripan_lokasi_po >= 85
                          || candidate.nominal_sama
                        )
                      )) || (mutasi.po_kandidat || []).some(candidate => (
                        Math.abs(Number(candidate.selisih_nominal ?? Infinity)) <= toleranceValue
                        && (candidate.penerima_cocok || candidate.kemiripan_supplier >= 65)
                      ));
                      const label = mutasi.status_final === "arus_masuk"
                        ? "Kas masuk"
                        : mutasi.status_final === "non_pembelian"
                          ? mutasi.non_pembelian_label || "Non-pembelian"
                          : ["cocok_blj", "cocok_po", "cocok_invoice"].includes(mutasi.status_final)
                            ? mutasi.status_final_label
                            : hasSuggestion ? "Saran tersedia" : "Perlu tindakan";
                      const color = mutasi.status_final === "arus_masuk"
                        ? "#047857"
                        : ["cocok_blj", "cocok_po", "cocok_invoice", "non_pembelian"].includes(mutasi.status_final)
                          ? "#047857"
                          : hasSuggestion ? "#92400e" : "#b91c1c";
                      const previousRecipient = index > 0
                        ? visibleMutasis[index - 1].penerima_bank || visibleMutasis[index - 1].deskripsi
                        : null;
                      return (
                        <Fragment key={mutasi.id}>
                          {groupBySupplier && recipient !== previousRecipient && (
                            <tr style={{ background: "var(--color-background)" }}>
                              <th colSpan={6} style={{ textAlign: "left", padding: "8px 10px", color: "var(--color-muted)", fontSize: 12 }}>
                                {recipient}
                              </th>
                            </tr>
                          )}
                          <tr style={{ borderTop: "1px solid var(--color-border)" }}>
                            <td style={{ padding: 10, whiteSpace: "nowrap" }}>{formatDate(mutasi.tanggal)}</td>
                            <td style={{ padding: 10, fontWeight: 600, maxWidth: 260 }}>
                              <div>{recipient}</div>
                              {memorySuggestions.map(suggestion => {
                                const hasSupplierCandidate = [
                                  ...(mutasi.kandidat || []),
                                  ...(mutasi.po_kandidat || []),
                                ].some(candidate => candidate.supplier_id === suggestion.supplier_id);
                                const createNoteParams = new URLSearchParams({
                                  mutasi_id: String(mutasi.id),
                                  tanggal_belanja: mutasi.tanggal,
                                  supplier_id: String(suggestion.supplier_id),
                                  jumlah_transfer: String(mutasi.jumlah),
                                });
                                return (
                                  <div key={suggestion.supplier_id} style={{ marginTop: 5, fontSize: 11, fontWeight: 400 }}>
                                    <strong style={{ color: "#047857" }}>Saran supplier: {suggestion.supplier_nama}</strong>
                                    {suggestion.memori_penerima && (
                                      <div style={{ color: "var(--color-muted)" }}>
                                        {suggestion.penerima} ({suggestion.bank}) · memori dikonfirmasi {suggestion.confirmation_count}x
                                      </div>
                                    )}
                                    {suggestion.konteks?.map(context => (
                                      <div key={`${context.jenis}:${context.kata}`} style={{ color: "var(--color-muted)" }}>
                                        {context.kata} = {context.arti || supplierMemoryKindLabels[context.jenis] || context.jenis}
                                      </div>
                                    ))}
                                    {!hasSupplierCandidate && (
                                      <Link href={`/belanja/create?${createNoteParams.toString()}`} className="btn btn-ghost btn-sm" style={{ marginTop: 3 }}>
                                        Buat nota
                                      </Link>
                                    )}
                                  </div>
                                );
                              })}
                            </td>
                            <td style={{ padding: 10, maxWidth: 320, color: "var(--color-muted)" }}>
                              <span style={{ display: "-webkit-box", WebkitLineClamp: 2, WebkitBoxOrient: "vertical", overflow: "hidden" }}>
                                {mutasi.deskripsi || "—"}
                              </span>
                            </td>
                            <td style={{ padding: 10, textAlign: "right", whiteSpace: "nowrap", fontWeight: 700, color: mutasi.jenis === "kredit" ? "#047857" : "#334155" }}>
                              {mutasi.jenis === "kredit" ? "+" : "−"}{formatRupiah(mutasi.jumlah)}
                            </td>
                            <td style={{ padding: 10, whiteSpace: "nowrap" }}>
                              <span style={{ display: "inline-flex", alignItems: "center", borderRadius: 999, padding: "3px 8px", color, background: `${color}18`, fontSize: 11, fontWeight: 700 }}>
                                {label}
                              </span>
                            </td>
                            <td style={{ padding: 10 }}>
                              <button type="button" className="btn btn-ghost btn-sm" onClick={() => setSelectedMutasiId(mutasi.id)}>
                                Detail
                              </button>
                            </td>
                          </tr>
                        </Fragment>
                      );
                    })}
                  </tbody>
                </table>
                <style jsx>{`
                  @media (max-width: 640px) {
                    .reconciliation-table {
                      min-width: 0 !important;
                      table-layout: fixed;
                      font-size: 11px !important;
                    }
                    .reconciliation-table th,
                    .reconciliation-table td {
                      padding: 6px 4px !important;
                    }
                    .reconciliation-table th:nth-child(3),
                    .reconciliation-table td:nth-child(3) {
                      display: none;
                    }
                    .reconciliation-table th:nth-child(1),
                    .reconciliation-table td:nth-child(1) {
                      width: 19%;
                      white-space: normal !important;
                    }
                    .reconciliation-table th:nth-child(2),
                    .reconciliation-table td:nth-child(2) {
                      width: 25%;
                      overflow-wrap: anywhere;
                      white-space: normal;
                    }
                    .reconciliation-table th:nth-child(4),
                    .reconciliation-table td:nth-child(4) {
                      width: 25%;
                      white-space: normal !important;
                    }
                    .reconciliation-table th:nth-child(5),
                    .reconciliation-table td:nth-child(5) {
                      width: 18%;
                      white-space: normal !important;
                    }
                    .reconciliation-table th:nth-child(6),
                    .reconciliation-table td:nth-child(6) {
                      width: 13%;
                    }
                  }
                `}</style>
              </div>
            )}
          </div>
          {visibleMutasis.filter(item => item.id === selectedMutasiId).map(mutasi => {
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
              <div key={mutasi.id} role="presentation" onMouseDown={event => {
                if (event.target === event.currentTarget) setSelectedMutasiId(null);
              }} style={{ position: "fixed", inset: 0, zIndex: 1000, background: "rgba(15,23,42,0.42)" }}>
                <div role="dialog" aria-modal="true" aria-label="Detail rekonsiliasi mutasi" className="card" style={{ position: "absolute", right: 0, top: 0, bottom: 0, width: "min(760px, 96vw)", overflowY: "auto", borderRadius: 0, padding: 16, borderLeft: `4px solid ${resolvedStatus ? "#10b981" : hasCandidates ? "#f59e0b" : "#ef4444"}` }}>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 12 }}>
                    <strong>Detail transaksi</strong>
                    <button type="button" className="btn btn-ghost btn-sm" onClick={() => setSelectedMutasiId(null)}>Tutup</button>
                  </div>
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
                      <strong>{mutasi.penerima_bank || "Penerima tidak terbaca"}</strong>
                      <span style={{ color: "var(--color-muted)", fontSize: 12 }}>
                        {formatDate(mutasi.tanggal)}{mutasi.waktu ? ` • ${mutasi.waktu.slice(11, 16)}` : ""}
                      </span>
                      <span style={{
                        borderRadius: 99, padding: "2px 9px", fontSize: 11, fontWeight: 700,
                        color: statusColor,
                        background: resolvedStatus ? "rgba(16,185,129,0.1)" : hasCandidates ? "rgba(245,158,11,0.12)" : "rgba(239,68,68,0.1)",
                      }}>
                        {mutasi.status_final_label}
                      </span>
                    </div>
                    <details style={{ marginTop: 6, fontSize: 12 }}>
                      <summary style={{ cursor: "pointer", color: "var(--color-muted)" }}>Lihat keterangan rekening koran</summary>
                      <div style={{ marginTop: 5, whiteSpace: "pre-line" }}>{mutasi.deskripsi || "—"}</div>
                    </details>
                    {mutasi.saldo != null && (
                      <div style={{ fontSize: 11, color: "var(--color-muted)", marginTop: 5 }}>
                        Saldo akhir {formatRupiah(mutasi.saldo)}
                      </div>
                    )}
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
                        {visibleCandidates.map(kandidat => {
                          const difference = Math.abs(Number(
                            kandidat.selisih_nominal ?? (kandidat.nominal_sama ? 0 : Infinity),
                          ));
                          const hasMatchSignal = (
                            kandidat.penerima_cocok
                            || kandidat.nomor_referensi_cocok
                            || kandidat.nomor_po_cocok
                            || kandidat.kemiripan_nama >= 65
                            || kandidat.kemiripan_item >= 70
                            || kandidat.kemiripan_lokasi_po >= 85
                          );
                          const maybeMatch = difference <= toleranceValue
                            && !kandidat.alokasi_perlu_diperiksa
                            && hasMatchSignal;
                          const suggestionReasons = [
                            kandidat.penerima_cocok
                              ? "Penerima/alias cocok"
                              : kandidat.nomor_referensi_cocok
                                ? "Referensi mutasi cocok"
                                : kandidat.kemiripan_nama >= 65
                                  ? "Nama supplier mirip"
                                  : null,
                            Number.isFinite(difference)
                              ? difference === 0
                                ? "Nominal sama"
                                : `Selisih nominal ${formatRupiah(difference)}`
                              : null,
                            kandidat.selisih_tanggal_hari != null
                              ? `Tanggal ${Math.abs(kandidat.selisih_tanggal_hari)} hari`
                              : null,
                          ].filter(Boolean);
                          return (
                          <label key={kandidat.id} style={{ display: "flex", gap: 8, alignItems: "flex-start", padding: "8px 0", borderBottom: "1px solid var(--color-border)", cursor: "pointer", fontSize: 12 }}>
                            <input
                              type="checkbox"
                              checked={selectedIds.includes(String(kandidat.id))}
                              onChange={e => handleToggleTransaction(mutasi, kandidat, e.target.checked)}
                            />
                            <span>
                              <strong>{kandidat.nomor_transaksi}</strong> • {formatDate(kandidat.tanggal_belanja)} • {kandidat.supplier_nama || "Tanpa supplier"} • Total {formatRupiah(kandidat.total)}
                              <span style={{
                                display: "inline-block",
                                marginLeft: 6,
                                padding: "2px 6px",
                                borderRadius: 999,
                                color: maybeMatch ? "#92400e" : "#64748b",
                                background: maybeMatch ? "#fef3c7" : "#f1f5f9",
                                fontWeight: 700,
                              }}>
                                {maybeMatch ? "Mungkin · cocokkan manual" : "Tidak ada saran otomatis"}
                              </span>
                              {maybeMatch && (
                                <span style={{ display: "block", color: "var(--color-muted)", marginTop: 3 }}>
                                  Alasan: {suggestionReasons.join(" · ")}
                                </span>
                              )}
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
                              {kandidat.memori_konteks?.map(context => (
                                <span key={`${context.jenis}:${context.kata}`} style={{ display: "block", color: "#047857", marginTop: 3 }}>
                                  Memori {supplierMemoryKindLabels[context.jenis] || context.jenis}: {context.kata} = {context.arti || "terkait supplier"}
                                </span>
                              ))}
                            </span>
                          </label>
                          );
                        })}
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
                                    {po.memori_konteks?.map(context => (
                                      <div key={`${context.jenis}:${context.kata}`} style={{ color: "#047857", marginTop: 2 }}>
                                        Memori {supplierMemoryKindLabels[context.jenis] || context.jenis}: {context.kata} = {context.arti || "terkait supplier"}
                                      </div>
                                    ))}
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
                          {entry.action === "backfill_allocation"
                            && entry.details?.before === null
                            && !auditEntries[mutasi.id].some(
                              audit => audit.action === "undo_allocation_backfill"
                                && audit.details?.original_audit_id === entry.id
                            ) && (
                            <button
                              type="button"
                              className="btn btn-ghost btn-sm"
                              style={{ marginTop: 6 }}
                              onClick={() => handleUndoLegacyAllocation(entry.id)}
                            >
                              Batalkan koreksi ini
                            </button>
                          )}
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
              </div>
            );
          })}
          <details className="card" style={{ marginTop: 16, padding: 14 }}>
            <summary style={{ cursor: "pointer", fontWeight: 700 }}>
              Transfer belum jadi nota pada periode • {pendingTransfers.length} mutasi • {formatRupiah(pendingTransfers.reduce((total, transfer) => total + Number(transfer.jumlah || 0), 0))}
            </summary>
            {pendingTransferLoading ? (
              <div style={{ marginTop: 10, fontSize: 12, color: "var(--color-muted)" }}>Memuat transfer...</div>
            ) : pendingTransfers.length === 0 ? (
              <div style={{ marginTop: 10, fontSize: 12, color: "var(--color-muted)" }}>Tidak ada transfer yang menunggu nota pada periode ini.</div>
            ) : (
              <div style={{ overflowX: "auto", marginTop: 10 }}>
                <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12 }}>
                  <thead><tr>
                    <th style={{ textAlign: "left", padding: 8 }}>Tanggal</th>
                    <th style={{ textAlign: "left", padding: 8 }}>Penerima / keterangan bank</th>
                    <th style={{ textAlign: "right", padding: 8 }}>Nominal</th>
                    <th style={{ textAlign: "left", padding: 8 }}>Tindak lanjut</th>
                  </tr></thead>
                  <tbody>
                    {pendingTransfers.map(transfer => {
                      const poLinks = [
                        ...transfer.po_links,
                        ...transfer.transaksi_estimasi.map(estimate => ({
                          po_id: estimate.po_id,
                          nomor_po: `PO terkait ${estimate.nomor_transaksi}`,
                        })),
                      ].filter((po, index, rows) => rows.findIndex(item => item.po_id === po.po_id) === index);
                      const createNoteHref = `/belanja/create?${new URLSearchParams({
                        mutasi_id: String(transfer.id),
                        tanggal_belanja: transfer.tanggal,
                        supplier_id: transfer.supplier_id ? String(transfer.supplier_id) : "",
                        jumlah_transfer: String(transfer.jumlah),
                        bulan_sudah_dilaporkan: String(transfer.bulan_sudah_dilaporkan),
                      }).toString()}`;
                      const noteSupplierSuggestions = transfer.supplier_saran_memori?.length
                        ? transfer.supplier_saran_memori
                        : [{
                          supplier_id: transfer.supplier_id,
                          supplier_nama: transfer.supplier_nama,
                        }].filter(item => item.supplier_id);
                      return (
                        <tr key={transfer.id} style={{ borderTop: "1px solid var(--color-border)" }}>
                          <td style={{ padding: 8 }}>{formatDate(transfer.tanggal)}</td>
                          <td style={{ padding: 8 }}>
                            {transfer.supplier_nama || transfer.penerima_bank || transfer.deskripsi || "Penerima tidak terbaca"}
                            <div style={{ color: "var(--color-muted)", marginTop: 3 }}>{transfer.deskripsi}</div>
                          </td>
                          <td style={{ padding: 8, textAlign: "right", fontWeight: 700 }}>{formatRupiah(transfer.jumlah)}</td>
                          <td style={{ padding: 8 }}>
                            {transfer.bulan_sudah_dilaporkan && <div style={{ color: "#b91c1c", marginBottom: 6 }}>Peringatan: bulan transaksi ini sudah ditandai dilaporkan/ditutup.</div>}
                            {poLinks.length ? poLinks.map(po => (
                              <Link key={po.po_id} href={`/po/${po.po_id}#supplier-receipts`} className="btn btn-primary btn-sm">Catat nota · {po.nomor_po}</Link>
                            )                            ) : noteSupplierSuggestions.length ? noteSupplierSuggestions.map(suggestion => {
                              const params = new URLSearchParams({
                                mutasi_id: String(transfer.id),
                                tanggal_belanja: transfer.tanggal,
                                supplier_id: String(suggestion.supplier_id),
                                jumlah_transfer: String(transfer.jumlah),
                                bulan_sudah_dilaporkan: String(transfer.bulan_sudah_dilaporkan),
                              });
                              return (
                                <Link
                                  key={suggestion.supplier_id}
                                  href={`/belanja/create?${params.toString()}`}
                                  className="btn btn-primary btn-sm"
                                  style={{ marginRight: 4, marginBottom: 4 }}
                                >
                                  Buat nota · {suggestion.supplier_nama}
                                </Link>
                              );
                            }) : (
                              <Link href={createNoteHref} className="btn btn-primary btn-sm">Buat nota dari transfer</Link>
                            )}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </details>
        </>
      )}
    </div>
  );
}
