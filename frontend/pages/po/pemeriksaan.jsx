import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/router";
import { poApi } from "@/lib/api";
import { formatDate, formatRupiah } from "@/components/Layout";
import { useCurrentUser } from "@/lib/useCurrentUser";

const PAGE_SIZE = 50;
const VIEW_ROLES = ["super_admin", "admin", "finance"];

export default function POPemeriksaanPage() {
  const router = useRouter();
  const user = useCurrentUser();
  const canView = VIEW_ROLES.includes(user?.role);
  const isAdmin = ["super_admin", "admin"].includes(user?.role);
  const [overview, setOverview] = useState(null);
  const [page, setPage] = useState(1);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const search = typeof router.query.search === "string" ? router.query.search : "";

  const loadPage = useCallback(async (targetPage = 1, searchTerm = "") => {
    setLoading(true);
    setError("");
    try {
      const response = await poApi.healthOverview({
        page: targetPage,
        size: PAGE_SIZE,
        ...(searchTerm ? { search: searchTerm } : {}),
      });
      setOverview(response.data);
      setPage(response.data.pagination?.page || targetPage);
    } catch (err) {
      setError(err.response?.data?.detail || "Gagal memuat pemeriksaan PO dan pembelian.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!canView || !router.isReady) return undefined;
    let active = true;
    poApi.healthOverview({
      page: 1,
      size: PAGE_SIZE,
      ...(search ? { search } : {}),
    })
      .then(response => {
        if (!active) return;
        setOverview(response.data);
        setPage(response.data.pagination?.page || 1);
      })
      .catch(err => {
        if (active) setError(err.response?.data?.detail || "Gagal memuat pemeriksaan PO dan pembelian.");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => { active = false; };
  }, [canView, router.isReady, search]);

  if (!user) {
    return <div className="card">Memuat akses pengguna...</div>;
  }

  if (!canView) {
    return <div className="alert alert-error">Anda tidak memiliki akses untuk melihat pemeriksaan PO.</div>;
  }

  const summary = overview?.summary;
  const pagination = overview?.pagination;
  const gaps = overview?.transaksi_perlu_pemetaan || [];
  const firstRow = pagination?.total ? (pagination.page - 1) * pagination.size + 1 : 0;
  const lastRow = Math.min(pagination?.page * pagination?.size || 0, pagination?.total || 0);

  const handleSearch = (event) => {
    event.preventDefault();
    const formData = new FormData(event.currentTarget);
    const searchTerm = String(formData.get("search") || "").trim();
    if (searchTerm === search) {
      loadPage(1, searchTerm);
      return;
    }
    router.push({
      pathname: "/po/pemeriksaan",
      query: searchTerm ? { search: searchTerm } : {},
    }, undefined, { shallow: true });
  };

  return (
    <div>
      <div className="page-header">
        <div>
          <h1 className="page-title">Pemeriksaan PO & Pembelian</h1>
          <p className="page-subtitle">Daftar PO tanpa invoice, selisih invoice, dan transaksi yang belum terpetakan.</p>
        </div>
        <Link href="/po" className="btn btn-outline">← Kembali ke daftar PO</Link>
      </div>

      {error && <div className="alert alert-error">{error}</div>}
      {loading && !overview && <div className="card">Memuat pemeriksaan...</div>}

      {summary && (
        <>
          <form onSubmit={handleSearch} className="card" style={{ display: "flex", gap: 8, marginBottom: 16 }}>
            <input
              key={search}
              className="form-control"
              name="search"
              defaultValue={search}
              placeholder="Cari nama item, nomor transaksi, atau supplier..."
              aria-label="Cari transaksi belum terpetakan"
            />
            <button type="submit" className="btn btn-primary" disabled={loading}>Cari</button>
            {search && <Link href="/po/pemeriksaan" className="btn btn-ghost">Hapus filter</Link>}
          </form>

          <section className="card" style={{ marginBottom: 16 }}>
            <div className="card-title" style={{ marginBottom: 12 }}>Ringkasan kesehatan PO & pembelian</div>
            <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(160px, 1fr))", gap: 10 }}>
              {[
                ["PO aktif", summary.jumlah_po_aktif],
                ["PO tanpa invoice aktif", summary.po_perlu_invoice],
                ["Baris PO belum dibeli", summary.baris_po_belum_dibelanjakan],
                ["Belanja belum terpetakan", summary.baris_transaksi_perlu_pemetaan],
                ["Alokasi belanja berlebih", summary.baris_transaksi_alokasi_berlebih],
                ["Invoice total tidak cocok", summary.invoice_total_tidak_cocok],
              ].map(([label, count]) => (
                <div key={label} style={{ padding: 10, borderRadius: 8, background: count > 0 && label !== "PO aktif" ? "#fffbeb" : "#f8fafc" }}>
                  <div style={{ fontSize: 11, color: "var(--color-muted)" }}>{label}</div>
                  <div style={{ fontSize: 20, fontWeight: 800 }}>{count}</div>
                </div>
              ))}
            </div>
          </section>

          <section className="card" style={{ marginBottom: 16 }}>
            <div className="card-title" style={{ marginBottom: 12 }}>PO tanpa invoice aktif</div>
            {overview.po_perlu_invoice.length > 0 ? (
              <div className="table-wrapper">
                <table>
                  <thead><tr><th>Nomor PO</th><th>Status</th><th>Dapur</th><th>Aksi</th></tr></thead>
                  <tbody>
                    {overview.po_perlu_invoice.map(po => (
                      <tr key={po.id}>
                        <td><Link href={`/po/${po.id}`}>{po.nomor_po}</Link></td>
                        <td>{po.status}</td>
                        <td>{po.dapur || "—"}</td>
                        <td><Link className="btn btn-ghost btn-sm" href={`/po/${po.id}`}>Buka PO</Link></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <div style={{ color: "#166534", fontSize: 13 }}>✓ Semua PO aktif sudah memiliki invoice.</div>
            )}
          </section>

          <section className="card" style={{ marginBottom: 16 }}>
            <div className="card-title" style={{ marginBottom: 12 }}>Invoice dengan total detail berbeda</div>
            {overview.invoice_total_tidak_cocok.length > 0 ? (
              <div className="table-wrapper">
                <table>
                  <thead><tr><th>Nomor invoice</th><th style={{ textAlign: "right" }}>Total header</th><th style={{ textAlign: "right" }}>Total detail</th><th>Aksi</th></tr></thead>
                  <tbody>
                    {overview.invoice_total_tidak_cocok.map(invoice => (
                      <tr key={invoice.invoice_id}>
                        <td>{invoice.nomor_invoice}</td>
                        <td style={{ textAlign: "right" }}>{formatRupiah(invoice.total)}</td>
                        <td style={{ textAlign: "right" }}>{formatRupiah(invoice.total_detail)}</td>
                        <td><Link className="btn btn-ghost btn-sm" href={`/invoice/${invoice.invoice_id}`}>Periksa</Link></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <div style={{ color: "#166534", fontSize: 13 }}>✓ Tidak ada selisih total invoice.</div>
            )}
          </section>

          <section className="card">
            <div className="card-title" style={{ marginBottom: 12 }}>Transaksi belum terpetakan</div>
            <div style={{ color: "var(--color-muted)", fontSize: 12, marginBottom: 12 }}>
              Daftar ini mencakup transaksi yang belum dialokasikan penuh maupun alokasi yang melebihi qty pembelian.
              {search && ` Filter: ${search}.`}
            </div>
            {gaps.length > 0 ? (
              <>
                <div className="table-wrapper">
                  <table>
                    <thead><tr><th>Transaksi</th><th>Item</th><th>Qty belum terpetakan</th><th>PO terhubung</th><th>Aksi</th></tr></thead>
                    <tbody>
                      {gaps.map(gap => (
                        <tr key={gap.detail_id}>
                          <td>
                            {isAdmin ? <Link href={`/belanja/${gap.transaksi_id}`}>{gap.nomor_transaksi}</Link> : gap.nomor_transaksi}
                            <div style={{ fontSize: 11, color: "var(--color-muted)" }}>{formatDate(gap.tanggal_belanja)}</div>
                          </td>
                          <td>{gap.nama_item}</td>
                          <td style={{ color: gap.status === "alokasi_berlebih" ? "#b91c1c" : "#b45309" }}>
                            {gap.status === "alokasi_berlebih" ? `Lebih ${Math.abs(gap.qty_belum_terpetakan)}` : gap.qty_belum_terpetakan}
                          </td>
                          <td>
                            {gap.po_terkait.length > 0
                              ? gap.po_terkait.map((po, index) => (
                                <span key={`${po.id || po.nomor_po}-${index}`}>
                                  {index > 0 && ", "}
                                  {po.id
                                    ? <Link href={`/po/${po.id}`}>{po.nomor_po || `PO-${po.id}`}</Link>
                                    : po.nomor_po}
                                </span>
                              ))
                              : "—"}
                          </td>
                          <td>{isAdmin ? <Link className="btn btn-ghost btn-sm" href={`/belanja/edit/${gap.transaksi_id}`}>Perbaiki</Link> : "Perlu ditangani admin"}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, padding: "12px 0", flexWrap: "wrap" }}>
                  <span style={{ fontSize: 13, color: "var(--color-muted)" }}>
                    Menampilkan {firstRow}–{lastRow} dari {pagination.total} baris · Halaman {pagination.page} dari {pagination.total_pages}
                  </span>
                  <div style={{ display: "flex", gap: 8 }}>
                    <button className="btn btn-ghost btn-sm" disabled={loading || page <= 1} onClick={() => loadPage(page - 1, search)}>
                      ← Sebelumnya
                    </button>
                    <button className="btn btn-ghost btn-sm" disabled={loading || page >= pagination.total_pages} onClick={() => loadPage(page + 1, search)}>
                      Berikutnya →
                    </button>
                  </div>
                </div>
              </>
            ) : (
              <div style={{ color: search ? "var(--color-muted)" : "#166534", fontSize: 13 }}>
                {search
                  ? "Tidak ada transaksi belum terpetakan yang cocok dengan pencarian."
                  : "✓ Semua transaksi sudah dialokasikan penuh ke PO."}
              </div>
            )}
          </section>
        </>
      )}
    </div>
  );
}
