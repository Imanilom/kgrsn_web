import axios from "axios";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000/api";

const api = axios.create({
  baseURL: API_BASE,
  headers: { "Content-Type": "application/json" },
});

// Attach token ke setiap request
api.interceptors.request.use((config) => {
  if (typeof window !== "undefined") {
    const token = localStorage.getItem("access_token");
    if (token) config.headers.Authorization = `Bearer ${token}`;
  }
  return config;
});

export function formatApiDetail(detail) {
  if (!detail) return "";
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    const messages = detail
      .map((item) => {
        if (typeof item === "string") return item;
        if (item && typeof item === "object") {
          const loc = Array.isArray(item.loc)
            ? item.loc.filter((part) => part !== "body").join(".")
            : "";
          const msg = item.msg || item.message || JSON.stringify(item);
          return loc ? `${loc}: ${msg}` : msg;
        }
        return String(item);
      })
      .filter(Boolean);
    return messages.join("; ");
  }
  if (typeof detail === "object") {
    return detail.msg || detail.message || JSON.stringify(detail);
  }
  return String(detail);
}

export function getApiErrorMessage(err, fallback = "Terjadi kesalahan") {
  return formatApiDetail(err?.response?.data?.detail) || fallback;
}

// Handle 401 - redirect ke login, dan normalisasi detail error validasi (422) agar aman dirender React
api.interceptors.response.use(
  (res) => res,
  (err) => {
    if (err.response?.data && typeof err.response.data === "object" && err.response.data.detail != null) {
      const detail = err.response.data.detail;
      if (typeof detail !== "string") {
        err.response.data.rawDetail = detail;
        err.response.data.detail = formatApiDetail(detail);
      }
    }
    if (err.response?.status === 401 && typeof window !== "undefined") {
      localStorage.removeItem("access_token");
      localStorage.removeItem("user");
      window.location.href = "/login";
    }
    return Promise.reject(err);
  }
);

export default api;

// ─── Auth ─────────────────────────────────────────────────────────────────────
export const authApi = {
  login: (username, password) => api.post("/auth/login", { username, password }),
  me: () => api.get("/auth/me"),
  getUsers: () => api.get("/auth/users"),
  createUser: (data) => api.post("/auth/users", data),
  updateUser: (id, data) => api.put(`/auth/users/${id}`, data),
  deleteUser: (id) => api.delete(`/auth/users/${id}`),
};

// ─── Dapur ────────────────────────────────────────────────────────────────────
export const dapurApi = {
  list: (params) => api.get("/dapur/", { params }),
  get: (id) => api.get(`/dapur/${id}`),
  create: (data) => api.post("/dapur/", data),
  update: (id, data) => api.put(`/dapur/${id}`, data),
  // Alias untuk update konfigurasi laporan (laporan_terpisah, overhead_persen)
  updateConfig: (id, data) => api.put(`/dapur/${id}`, data),
  delete: (id) => api.delete(`/dapur/${id}`),
};


// ─── Master Item ──────────────────────────────────────────────────────────────
export const itemApi = {
  list: (params) => api.get("/master/items", { params }),
  get: (id) => api.get(`/master/items/${id}`),
  create: (data) => api.post("/master/items", data),
  update: (id, data) => api.put(`/master/items/${id}`, data),
  bulkDelete: (data) => api.post("/master/items/bulk-delete", data),
  uploadBatch: (formData) => api.post("/master/items/batch", formData, {
    headers: { "Content-Type": "multipart/form-data" }
  }),
};

// ─── Master Harga ─────────────────────────────────────────────────────────────
export const hargaApi = {
  list: (params) => api.get("/master/harga", { params }),
  current: () => api.get("/master/harga/current"),
  create: (data) => api.post("/master/harga", data),
  update: (id, data) => api.put(`/master/harga/${id}`, data),
  delete: (id) => api.delete(`/master/harga/${id}`),
  bulkDelete: (data) => api.post("/master/harga/bulk-delete", data),
};


// ─── PO ───────────────────────────────────────────────────────────────────────
export const poApi = {
  list: (params) => api.get("/po/", { params }),
  get: (id) => api.get(`/po/${id}`),
  create: (data) => api.post("/po/", data),
  recommend: (data) => api.post("/po/recommendations", data),
  update: (id, data) => api.put(`/po/${id}`, data),
  approve: (id) => api.post(`/po/${id}/approve`),
  supplierRecommendations: (params) => api.get("/po/supplier-recommendations", { params }),
  supplierReceipts: (id) => api.get(`/po/${id}/supplier-receipts`),
  syncSupplierReceiptEstimates: (id) => api.post(`/po/${id}/supplier-receipts/sync`),
  saveSupplierMapping: (id, data) => api.post(`/po/${id}/supplier-mappings`, data),
  saveFutureSupplierPreference: (id, data) => api.post(`/po/${id}/supplier-preferences`, data),
  reassignSupplierMappings: (id, data) => api.post(`/po/${id}/supplier-reassignments`, data),
  confirmSupplierReceipt: (id, data) => api.post(`/po/${id}/supplier-receipts`, data),
  savePartialSupplierReceipt: (id, data) => api.post(`/po/${id}/supplier-receipts/partial`, data),
  finalizeSupplierReceipt: (id, data) => api.post(`/po/${id}/supplier-receipts/final`, data),
  applyPriceImpact: (data) => api.post("/po/price-impact/apply", data),
  syncSalesPrices: (id, item_ids) => api.post(`/po/${id}/sync-sales-prices`, { item_ids }),
  pendingReceipts: (params) => api.get("/po/pending-receipts", { params }),
  budgetBreakdown: (dapurId, tanggal) =>
    api.get(`/po/budget-breakdown/${dapurId}`, { params: { tanggal } }),
  delete: (id, permanent = false) => api.delete(`/po/${id}`, { params: { permanent } }),
  downloadMarketlist: (params) => api.get("/po/marketlist/pdf", { params, responseType: "blob" }),
  verifyJadwal: (dapurId, tanggalPo) => api.get(`/po/verify-jadwal/${dapurId}/${tanggalPo}`),
  addDetail: (poId, data) => api.post(`/po/${poId}/details`, data),
  updateDetail: (detailId, data) => api.put(`/po/details/${detailId}`, data),
  deleteDetail: (detailId) => api.delete(`/po/details/${detailId}`),
  reorderDetails: (poId, detailIds) => api.put(`/po/${poId}/details/reorder`, { detail_ids: detailIds }),
  // Cari PO draft untuk dapur + tanggal tertentu + jenis_po tertentu
  findDraft: (dapurId, tanggal, jenisPo) => api.get("/po/", { params: { dapur_id: dapurId, status: "draft", tanggal_po: tanggal, jenis_po: jenisPo } })
    .then(r => (r.data.data || []).find(p => p.tanggal_po === tanggal && p.jenis_po === jenisPo) || null),
  // Ambil status pembelian (qty terbeli) per item di PO
  belanjaStatus: (poId) => api.get(`/po/${poId}/belanja-status`),
  belanjaHealth: (poId) => api.get(`/po/${poId}/health`),
  healthOverview: (params) => api.get("/po/health", { params }),
  // Sync harga jual dari Master Harga
  syncHarga: (id) => api.post(`/po/${id}/sync-harga`),
  syncAllHarga: () => api.post("/po/sync-all-harga"),
  // Rekap PDF daftar PO (untuk dikirim ke tim)
  downloadRekapPDF: (params) => api.get("/po/rekap/pdf", { params, responseType: "blob" }),
  // Download banyak PO dalam 1 PDF (tiap PO 1 halaman)
  downloadBulkPDF: (poIds) => api.post("/po/bulk-pdf", { po_ids: poIds }, { responseType: "blob" }),
};

// ─── Konfigurasi System ───────────────────────────────────────────────────────
export const configApi = {
  list: () => api.get("/config/"),
  update: (kunci, nilai) => api.put(`/config/${kunci}`, { nilai }),
  // Helper: ambil margin sebagai float (contoh: 15 untuk 15%)
  getMargin: () => api.get("/config/").then(r => {
    const m = r.data.find(c => c.kunci === "margin_persen");
    return m ? parseFloat(m.nilai) : 15;
  }),
};

// ─── Transaksi Belanja ─────────────────────────────────────────────────────────
export const belanjaApi = {
  list: (params, config = {}) => api.get("/belanja/", { params, ...config }),
  get: (id) => api.get(`/belanja/${id}`),
  create: (data) => api.post("/belanja/", data),
  update: (id, data) => api.put(`/belanja/${id}`, data),
  updateEstimate: (id, data) => api.put(`/belanja/${id}/estimate`, data),
  updatePoTransaction: (transactionId, poId, data) =>
    api.put(`/belanja/${transactionId}/po/${poId}/adjustment`, data),
  delete: (id) => api.delete(`/belanja/${id}`),
  bayar: (id, data) => api.post(`/belanja/${id}/bayar`, data || {}),
  konsolidasiHutang: (data) => api.post("/belanja/konsolidasi-hutang", data),
  syncPoHutang: () => api.post("/belanja/sync-po-hutang"),
  // Auto-match: cari PO yang memiliki item ini beserta qty sisa
  matchPO: (itemId, tanggal, dapurId, jenisPo) => api.get(`/belanja/match-po/${itemId}`, { params: { ...(tanggal ? { tanggal } : {}), ...(dapurId ? { dapur_id: dapurId } : {}), ...(jenisPo ? { jenis_po: jenisPo } : {}) } }),
  matchPOByName: (nama, tanggal, dapurId, jenisPo) => api.get(`/belanja/match-po-by-name`, { params: { nama, ...(tanggal ? { tanggal } : {}), ...(dapurId ? { dapur_id: dapurId } : {}), ...(jenisPo ? { jenis_po: jenisPo } : {}) } }),
  getInvoiceItems: (params) => api.get(`/belanja/invoice-items`, { params }),
  availablePOs: (params) => api.get("/belanja/available-pos", { params }),
};

// ─── Rekonsiliasi Mutasi Kas ──────────────────────────────────────────────────
export const rekonsiliasiKasApi = {
  list: (params) => api.get("/rekonsiliasi-kas/", { params }),
  dailySummary: (params) => api.get("/rekonsiliasi-kas/arus-kas", { params }),
  unmatchedTransactions: (params) => api.get("/rekonsiliasi-kas/unmatched-transactions", { params }),
  transfersWithoutNote: (params) => api.get("/rekonsiliasi-kas/transfers-without-note", { params }),
  supplierAliases: () => api.get("/rekonsiliasi-kas/supplier-aliases"),
  createSupplierAlias: (data) => api.post("/rekonsiliasi-kas/supplier-aliases", data),
  updateSupplierAlias: (id, data) => api.put(`/rekonsiliasi-kas/supplier-aliases/${id}`, data),
  deleteSupplierAlias: (id) => api.delete(`/rekonsiliasi-kas/supplier-aliases/${id}`),
  supplierAliasAudit: (id) => api.get(`/rekonsiliasi-kas/supplier-aliases/${id}/audit`),
  supplierAliasHistoryPreview: () => api.get("/rekonsiliasi-kas/supplier-aliases/history-preview"),
  activateSupplierAliasHistory: (keys) => api.post(
    "/rekonsiliasi-kas/supplier-aliases/history-activate",
    { keys },
  ),
  supplierContextHistoryPreview: () => api.get("/rekonsiliasi-kas/supplier-aliases/context-preview"),
  activateSupplierContextHistory: (memories) => api.post(
    "/rekonsiliasi-kas/supplier-aliases/context-activate",
    { memories },
  ),
  recipientParsePreview: (params) => api.get(
    "/rekonsiliasi-kas/supplier-aliases/recipient-preview",
    { params },
  ),
  applyRecipientParse: (mutasiIds) => api.post(
    "/rekonsiliasi-kas/supplier-aliases/recipient-apply",
    { mutasi_ids: mutasiIds },
  ),
  undoRecipientParse: (auditIds) => api.post(
    "/rekonsiliasi-kas/supplier-aliases/recipient-undo",
    { audit_ids: auditIds },
  ),
  classificationCategories: () => api.get("/rekonsiliasi-kas/classification-categories"),
  classificationRules: () => api.get("/rekonsiliasi-kas/classification-rules"),
  createClassificationRule: (data) => api.post("/rekonsiliasi-kas/classification-rules", data),
  updateClassificationRule: (id, data) => api.put(`/rekonsiliasi-kas/classification-rules/${id}`, data),
  deleteClassificationRule: (id) => api.delete(`/rekonsiliasi-kas/classification-rules/${id}`),
  classify: (mutasiId, data) => api.post(`/rekonsiliasi-kas/${mutasiId}/classify`, data),
  clearClassification: (mutasiId) => api.delete(`/rekonsiliasi-kas/${mutasiId}/classify`),
  classifyBulk: (data) => api.post("/rekonsiliasi-kas/classify-bulk", data),
  audit: (params) => api.get("/rekonsiliasi-kas/audit", { params }),
  certainMatchesPreview: (params) => api.get("/rekonsiliasi-kas/certain-matches/preview", { params }),
  certainMatchesConfirm: (data) => api.post("/rekonsiliasi-kas/certain-matches/confirm", data),
  certainMatchesUndo: (data) => api.post("/rekonsiliasi-kas/certain-matches/undo", data),
  importPreview: (formData) => api.post("/rekonsiliasi-kas/import/preview", formData, {
    headers: { "Content-Type": "multipart/form-data" },
  }),
  allocationBackfillPreview: () => api.get("/rekonsiliasi-kas/allocation-backfill/preview"),
  allocationBackfillApply: (data) => api.post("/rekonsiliasi-kas/allocation-backfill/apply", data),
  allocationBackfillUndo: (auditId) => api.post(`/rekonsiliasi-kas/allocation-backfill/${auditId}/undo`),
  autoMatch: () => api.post("/rekonsiliasi-kas/auto-match"),
  candidates: (mutasiId, q) => api.get(`/rekonsiliasi-kas/${mutasiId}/candidates`, { params: { q } }),
  suggestion: (mutasiId) => api.get(`/rekonsiliasi-kas/${mutasiId}/suggestion`),
  matchInvoiceItems: (mutasiId, invoiceDetailIds) => api.post(
    `/rekonsiliasi-kas/${mutasiId}/match-invoice-items`,
    { invoice_detail_ids: invoiceDetailIds },
  ),
  poCandidates: (mutasiId, q) => api.get(`/rekonsiliasi-kas/${mutasiId}/po-candidates`, { params: { q } }),
  invoiceCandidates: (mutasiId, q) => api.get(`/rekonsiliasi-kas/${mutasiId}/invoice-candidates`, { params: { q } }),
  matchPO: (mutasiId, pos, simpanAliasPenerima = false) => api.post(
    `/rekonsiliasi-kas/${mutasiId}/match-po`,
    { pos, simpan_alias_penerima: simpanAliasPenerima },
  ),
  matchInvoice: (mutasiId, invoices, simpanAliasPenerima = false) => api.post(
    `/rekonsiliasi-kas/${mutasiId}/match-invoice`,
    { invoices, simpan_alias_penerima: simpanAliasPenerima },
  ),
  import: (formData) => api.post("/rekonsiliasi-kas/import", formData, {
    headers: { "Content-Type": "multipart/form-data" },
  }),
  match: (mutasiId, data) => api.post(
    `/rekonsiliasi-kas/${mutasiId}/match`,
    Array.isArray(data) ? { transaksi_belanja_ids: data } : data,
  ),
  unmatch: (mutasiId) => api.post(`/rekonsiliasi-kas/${mutasiId}/unmatch`),
};

// ─── Invoice ──────────────────────────────────────────────────────────────────
export const invoiceApi = {
  list: (params) => api.get("/invoice/", { params }),
  recap: (params) => api.get("/invoice/recap", { params }),
  trackingBelanja: (params) => api.get("/invoice/tracking-belanja", { params }),
  get: (id) => api.get(`/invoice/${id}`),
  delete: (id) => api.delete(`/invoice/${id}`),
  generate: (poId, data) => api.post(`/invoice/generate/${poId}`, data),
  update: (id, data) => api.put(`/invoice/${id}`, data),
  addDetail: (id, data) => api.post(`/invoice/${id}/details`, data),
  updateDetail: (detailId, data) => api.put(`/invoice/details/${detailId}`, data),
  deleteDetail: (detailId) => api.delete(`/invoice/details/${detailId}`),
  reorderDetails: (invoiceId, detailIds) => api.put(`/invoice/${invoiceId}/details/reorder`, { detail_ids: detailIds }),
  markPaid: (id) => api.put(`/invoice/${id}/paid`),
  download: (id) => api.get(`/invoice/${id}/download`, { responseType: "blob" }),
  downloadUrl: (id) => `${API_BASE}/invoice/${id}/download`,
  downloadWithMargin: (id) => api.get(`/invoice/${id}/download-with-margin`, { responseType: "blob" }),
  margin: (id) => api.get(`/invoice/${id}/margin`),
};

// ─── Invoice Kendaraan ────────────────────────────────────────────────────────
export const invoiceKendaraanApi = {
  list: (params) => api.get("/invoice-kendaraan/", { params }),
  get: (id) => api.get(`/invoice-kendaraan/${id}`),
  create: (data) => api.post("/invoice-kendaraan/", data),
  update: (id, data) => api.put(`/invoice-kendaraan/${id}`, data),
  delete: (id) => api.delete(`/invoice-kendaraan/${id}`),
  markPaid: (id) => api.put(`/invoice-kendaraan/${id}/paid`),
  download: (id) => api.get(`/invoice-kendaraan/${id}/download`, { responseType: "blob" }),
  downloadUrl: (id) => `${API_BASE}/invoice-kendaraan/${id}/download`,
};

// ─── Surat Jalan ──────────────────────────────────────────────────────────────
export const sjApi = {
  list: (params) => api.get("/surat-jalan/", { params }),
  get: (id) => api.get(`/surat-jalan/${id}`),
  generate: (poId, data) => api.post(`/surat-jalan/generate/${poId}`, data),
  markReceived: (id) => api.put(`/surat-jalan/${id}/received`),
  download: (id) => api.get(`/surat-jalan/${id}/download`, { responseType: "blob" }),
  downloadUrl: (id) => `${API_BASE}/surat-jalan/${id}/download`,
};

// ─── RAB ──────────────────────────────────────────────────────────────────────
export const rabApi = {
  list: (params) => api.get("/rab/", { params }),
  get: (id) => api.get(`/rab/${id}`),
  create: (data) => api.post("/rab/", data),
};

// ─── Dashboard ────────────────────────────────────────────────────────────────
export const dashboardApi = {
  financialSummary: (params, config = {}) => api.get("/dashboard/financial-summary", { params, ...config }),
  summary: () => api.get("/dashboard/summary"),
  poPerDapur: () => api.get("/dashboard/po-per-dapur"),
  monthlyTrend: (tahun) => api.get("/dashboard/monthly-trend", { params: { tahun } }),
  pendingReceipts: (params) => api.get("/po/pending-receipts", { params }),
};

// ─── Jadwal PM & Pagu ─────────────────────────────────────────────────────────
export const jadwalPMApi = {
  list: (params) => api.get("/jadwal-pm/", { params }),
  create: (data) => api.post("/jadwal-pm/", data),
  bulk: (data) => api.post("/jadwal-pm/bulk", data),
  update: (id, data) => api.put(`/jadwal-pm/${id}`, data),
  delete: (id) => api.delete(`/jadwal-pm/${id}`),
  paguCheck: (dapur_id, tanggal) =>
    api.get("/jadwal-pm/pagu-check", { params: { dapur_id, tanggal } }),
  weeklySummary: (tanggal, dapur_id) =>
    api.get("/jadwal-pm/weekly-summary", { params: { tanggal, dapur_id } }),
};

// ─── PO Realisasi ─────────────────────────────────────────────────────────────
export const realisasiApi = {
  list: (params) => api.get("/realisasi/", { params }),
  get: (id) => api.get(`/realisasi/${id}`),
  create: (data) => api.post("/realisasi/", data),
  update: (id, data) => api.put(`/realisasi/${id}`, data),
  updateDetail: (realisasiId, detailId, data) =>
    api.put(`/realisasi/${realisasiId}/detail/${detailId}`, data),
  addDetail: (realisasiId, data) =>
    api.post(`/realisasi/${realisasiId}/detail`, data),
  submit: (id) => api.post(`/realisasi/${id}/submit`),
  approve: (id) => api.post(`/realisasi/${id}/approve`),
  reject: (id) => api.post(`/realisasi/${id}/reject`),
  generateInvoice: (id, data) => api.post(`/realisasi/${id}/generate-invoice`, data),
  geser: (id, data) => api.post(`/realisasi/${id}/geser`, data),
  deleteDetail: (detailId) => api.delete(`/realisasi/details/${detailId}`),
};

// ─── Rekap Mingguan ───────────────────────────────────────────────────────────
export const rekapApi = {
  list: () => api.get("/rekap/"),
  get: (id) => api.get(`/rekap/${id}`),
  preview: (tanggal) => api.get("/rekap/preview/minggu", { params: { tanggal } }),
  create: (data) => api.post("/rekap/", data),
  generateInvoice: (id, data) => api.post(`/rekap/${id}/generate-invoice`, data),
  downloadInvoiceUrl: (id) => `${API_BASE}/rekap/${id}/download-invoice`,
  delete: (id) => api.delete(`/rekap/${id}`),
};

// ─── Supplier ─────────────────────────────────────────────────────────────────
export const supplierApi = {
  list: (params) => api.get("/supplier/", { params }),
  get: (id) => api.get(`/supplier/${id}`),
  create: (data) => api.post("/supplier/", data),
  update: (id, data) => api.put(`/supplier/${id}`, data),
  delete: (id) => api.delete(`/supplier/${id}`),
  merge: (sourceId, data) => api.post(`/supplier/${sourceId}/merge`, data),
  mergeGroup: (data) => api.post("/supplier/merge-group", data),
  mergeDuplicates: () => api.post("/supplier/merge-duplicates"),
  hutangSummary: (id) => api.get(`/supplier/${id}/hutang-summary`),
  importExcel: (formData) => api.post("/supplier/import-excel", formData, {
    headers: { "Content-Type": "multipart/form-data" },
  }),
};

// ─── Hutang Supplier ──────────────────────────────────────────────────────────
export const hutangApi = {
  list: (params) => api.get("/hutang/", { params }),
  get: (id) => api.get(`/hutang/${id}`),
  create: (data) => api.post("/hutang/", data),
  bayar: (id, data) => api.post(`/hutang/${id}/bayar`, data),
  summary: (params) => api.get("/hutang/summary", { params }),
  delete: (id) => api.delete(`/hutang/${id}`),
  uploadBukti: (pembayaranId, formData) => api.post(`/hutang/pembayaran/${pembayaranId}/bukti`, formData, {
    headers: { "Content-Type": "multipart/form-data" },
  }),
};

// ─── Piutang Dapur ────────────────────────────────────────────────────────────
export const piutangApi = {
  list: (params) => api.get("/piutang/", { params }),
  create: (data) => api.post("/piutang/", data),
  bayar: (id, data) => api.post(`/piutang/${id}/bayar`, data),
  summary: () => api.get("/piutang/summary"),
};

// ─── Operasional Cost ─────────────────────────────────────────────────────────
export const operasionalApi = {
  list: (params) => api.get("/operasional/", { params }),
  create: (data) => api.post("/operasional/", data),
  update: (id, data) => api.put(`/operasional/${id}`, data),
  delete: (id) => api.delete(`/operasional/${id}`),
};

// ─── Rekap Pembelanjaan ───────────────────────────────────────────────────────
export const rekapPembeljanApi = {
  list: (params) => api.get("/rekap-pembelanjaan/", { params }),
  get: (id) => api.get(`/rekap-pembelanjaan/${id}`),
  createOtomatis: (data, params) => api.post("/rekap-pembelanjaan/otomatis", data, { params }),
  createManual: (data) => api.post("/rekap-pembelanjaan/manual", data),
  addDetail: (id, data) => api.post(`/rekap-pembelanjaan/${id}/details`, data),
  catatHutang: (id, params) => api.post(`/rekap-pembelanjaan/${id}/catat-hutang`, null, { params }),
  // Authenticated download — mengirim token lewat axios, bukan direct link
  downloadPdf: (id) => api.get(`/rekap-pembelanjaan/${id}/pdf`, { responseType: "blob" }),
  // Legacy: downloadUrl dipakai jika perlu raw URL (hindari, gunakan downloadPdf)
  downloadUrl: (id) => `${API_BASE}/rekap-pembelanjaan/${id}/pdf`,
  delete: (id) => api.delete(`/rekap-pembelanjaan/${id}`),
};

// ─── Laporan Keuangan ─────────────────────────────────────────────────────────
export const laporanApi = {
  pembelanjaan: (startDate, endDate, dapurId) =>
    api.get("/laporan/pembelanjaan", { params: { start_date: startDate, end_date: endDate, dapur_id: dapurId } }),
  pembelianPerGrup: (startDate, endDate) =>
    api.get("/laporan/pembelanjaan/per-grup", { params: { start_date: startDate, end_date: endDate } }),
  margin: (startDate, endDate, dapurId, options = {}) =>
    api.get("/laporan/margin", { params: { start_date: startDate, end_date: endDate, dapur_id: dapurId, ...options } }),
  periodStatus: (month) => api.get("/laporan/periode/status", { params: { bulan: month } }),
  markPeriodReported: (month) => api.post("/laporan/periode/tandai-dilaporkan", { bulan: month }),
  operasional: (startDate, endDate, dapurId) =>
    api.get("/laporan/operasional", { params: { start_date: startDate, end_date: endDate, dapur_id: dapurId } }),
  hutangPiutang: (startDate, endDate, dapurId) =>
    api.get("/laporan/hutang-piutang", { params: { start_date: startDate, end_date: endDate, dapur_id: dapurId } }),
  labaRugi: (startDate, endDate, dapurId, jenisInvoice, includeDraft = false, options = {}) =>
    api.get("/laporan/laba-rugi", { params: { start_date: startDate, end_date: endDate, dapur_id: dapurId, jenis_invoice: jenisInvoice, include_draft: includeDraft, ...options } }),
  labaRugiPerGrup: (startDate, endDate) =>
    api.get("/laporan/laba-rugi/per-grup", { params: { start_date: startDate, end_date: endDate } }),
  ringkasan: (tahun, dapurId, options = {}) =>
    api.get("/laporan/ringkasan", { params: { tahun, dapur_id: dapurId, ...options } }),
  rekonsiliasiTotal: (params) => api.get("/laporan/rekonsiliasi-total", { params }),
  perbaikiRekonsiliasiAman: (data) => api.post("/laporan/rekonsiliasi-total/perbaiki-aman", data),
  rabMingguanAkuntan: (dapurId, tanggal) => 
    api.get("/laporan/akuntan/rab-mingguan", { params: { dapur_id: dapurId, tanggal } }),
};

// ─── Tren Harga & Analitik ────────────────────────────────────────────────────
export const trenHargaApi = {
  mini:          (nama)   => api.get(`/tren-harga/item/${encodeURIComponent(nama)}/mini`),
  detail:        (nama)   => api.get(`/tren-harga/item/${encodeURIComponent(nama)}`),
  batch:         (names)  => api.post("/tren-harga/batch", { items: names }),
  dashboard:     ()       => api.get("/tren-harga/dashboard"),
  items:         ()       => api.get("/tren-harga/items"),
  het:           (nama)   => api.get(`/tren-harga/het/${encodeURIComponent(nama)}`),
  importExcel:   ()       => api.post("/tren-harga/import-excel"),
  importUpload:  (formData) => api.post("/tren-harga/import-excel-upload", formData, {
    headers: { "Content-Type": "multipart/form-data" },
  }),
  forecast:      ()       => api.get("/tren-harga/forecast"),
};

// ─── Reimbursement ────────────────────────────────────────────────────────────
export const reimbursementApi = {
  list: (params) => api.get("/reimbursement/", { params }),
  get: (id) => api.get(`/reimbursement/${id}`),
  create: (data) => api.post("/reimbursement/", data),
  update: (id, data) => api.put(`/reimbursement/${id}`, data),
  uploadBukti: (id, formData) => api.post(`/reimbursement/${id}/bukti`, formData, {
    headers: { "Content-Type": "multipart/form-data" },
  }),
};

// ─── Belanja Harian ───────────────────────────────────────────────────────────
export const belanjaHarianApi = {
  summary: (params) => api.get("/belanja/summary-harian", { params }),
  weeklySummary: (params, config = {}) => api.get("/belanja/ringkasan-mingguan", { params, ...config }),
  saveWeeklyReview: (data) => api.post("/belanja/ringkasan-mingguan/review", data),
  saveWeeklyAlias: (data) => api.post("/belanja/ringkasan-mingguan/anggap-sama", data),
};

// ─── Database Backup ──────────────────────────────────────────────────────────
export const databaseApi = {
  export: () => api.get("/database/export", { responseType: "blob" }),
  import: (formData) => api.post("/database/import", formData, {
    headers: { "Content-Type": "multipart/form-data" },
  }),
};

// ─── Analitik & Benchmark Dapur ─────────────────────────────────────────────
export const analitikDapurApi = {
  summary: (params) => api.get("/analitik-dapur/summary", { params }),
  bahanBaku: (params) => api.get("/analitik-dapur/bahan-baku", { params }),
  komparasi: (params) => api.get("/analitik-dapur/komparasi", { params }),
  detailOverbudget: (dapurId, params) =>
    api.get(`/analitik-dapur/detail-overbudget/${dapurId}`, { params }),
};

// ─── Notifikasi ─────────────────────────────────────────────────────────────
export const notifikasiApi = {
  list: (limit = 20) => api.get("/notifikasi/", { params: { limit } }),
  read: (id) => api.put(`/notifikasi/${id}/read`),
  readAll: () => api.put("/notifikasi/read-all"),
};
