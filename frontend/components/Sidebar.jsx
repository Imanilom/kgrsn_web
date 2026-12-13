import { useEffect, useState } from "react";
import { useRouter } from "next/router";
import Link from "next/link";
import { poApi } from "@/lib/api";
import { useCurrentUser } from "@/lib/useCurrentUser";

const receiptRoles = ["super_admin", "admin", "admin_koperasi", "finance", "akuntan", "auditor"];

const menuGroups = [
  {
    label: "Utama",
    items: [
      { href: "/", icon: "📊", label: "Dashboard" },
    ],
  },
  {
    label: "Purchase Order",
    items: [
      { href: "/jadwal-pm", icon: "📅", label: "Jadwal PM & Pagu", roles: ["admin_koperasi", "auditor"] },
      { href: "/jadwal-pm/weekly", icon: "📊", label: "Rekap Pagu Mingguan", roles: ["admin_koperasi", "auditor"] },
      { href: "/po", icon: "📋", label: "Daftar PO", roles: ["admin", "super_admin", "admin_koperasi", "finance", "akuntan", "auditor"] },
      { href: "/po/pemeriksaan", icon: "🔎", label: "Pemeriksaan PO", roles: ["admin", "super_admin", "finance"] },
      { href: "/po/create", icon: "➕", label: "Buat PO Manual", roles: ["admin_koperasi"] },
      { href: "/po/import", icon: "📥", label: "Import PO dari Tabel", roles: ["admin_koperasi"] },
      { href: "/realisasi", icon: "✅", label: "PO Realisasi", roles: ["admin_koperasi", "auditor"] },
    ],
  },
  {
    label: "Pembelanjaan",
    roles: ["admin", "super_admin", "admin_koperasi", "auditor"],
    items: [
      { href: "/belanja", icon: "🛒", label: "Transaksi Belanja", roles: ["admin_koperasi", "auditor"] },
      { href: "/belanja/ringkasan-mingguan", icon: "📊", label: "Ringkasan Mingguan", roles: ["admin", "super_admin", "admin_koperasi", "auditor"] },
      { href: "/rekap-pembelanjaan", icon: "🛒", label: "Rekap Pembelanjaan", roles: ["auditor"] },
      { href: "/supplier", icon: "🏭", label: "Manajemen Supplier", roles: ["admin", "super_admin", "finance"] },
      { href: "/reimbursement", icon: "💸", label: "Reimbursement", roles: ["admin", "super_admin"] },
    ],
  },
  {
    label: "Dokumen",
    items: [
      { href: "/invoice", icon: "🧾", label: "Invoice", roles: ["admin_koperasi", "auditor"] },
      { href: "/invoice-kendaraan", icon: "🚚", label: "Invoice Kendaraan", roles: ["admin", "super_admin", "finance"] },
      { href: "/invoice/rekap", icon: "📦", label: "Rekap Item Invoice", roles: ["admin", "super_admin", "finance"] },
      { href: "/surat-jalan", icon: "🚛", label: "Surat Jalan", roles: ["admin_koperasi", "auditor"] },
      { href: "/rekap", icon: "📊", label: "Rekap Mingguan", roles: ["admin", "super_admin", "finance"] },
    ],
  },
  {
    label: "Hutang & Piutang",
    roles: ["admin", "super_admin", "finance", "admin_koperasi"],
    items: [
      { href: "/hutang", icon: "💸", label: "Hutang Supplier", roles: ["admin", "super_admin", "finance", "admin_koperasi"] },
      { href: "/pembayaran-supplier", icon: "💳", label: "Pembayaran Supplier", roles: ["admin", "super_admin", "finance"] },
      { href: "/piutang", icon: "💰", label: "Piutang Dapur", roles: ["admin", "super_admin", "finance"] },
      { href: "/overhead", icon: "🏢", label: "Overhead & Ops", roles: ["admin", "super_admin", "finance"] },
    ],
  },
  {
    label: "Laporan Keuangan",
    roles: ["admin", "super_admin", "finance"],
    items: [
      { href: "/laporan", icon: "📈", label: "Dashboard Laporan" },
      { href: "/laporan/laba-rugi", icon: "💹", label: "Laba Rugi" },
      { href: "/laporan/margin", icon: "📉", label: "Analisis Margin" },
      { href: "/analitik-dapur", icon: "⚖️", label: "Analitik Dapur & PM" },
      { href: "/harga-analitik", icon: "📊", label: "Tren Harga & Forecast" },
      { href: "/harga-forecast", icon: "🔮", label: "Harga Forecast" },
    ],
  },
  {
    label: "Akunting & Pelaporan",
    roles: ["akuntan", "admin", "super_admin", "finance"],
    items: [
      { href: "/laporan/rab-mingguan", icon: "📑", label: "RAB & Rekap Mingguan" },
    ],
  },

  {
    label: "Master Data",
    roles: ["admin", "super_admin", "finance", "admin_koperasi", "auditor"],
    items: [
      { href: "/master-harga", icon: "💰", label: "Master Harga", roles: ["admin_koperasi", "auditor"] },
      { href: "/master-item", icon: "📦", label: "Master Item", roles: ["admin", "super_admin", "finance"] },
      { href: "/dapur", icon: "🍳", label: "Dapur", roles: ["admin", "super_admin", "finance", "admin_koperasi", "auditor"] },
    ],
  },
  {
    label: "Keuangan",
    roles: ["admin", "super_admin", "finance"],
    items: [
      { href: "/rab", icon: "📑", label: "RAB" },
    ],
  },
  {
    label: "Kas & Rekonsiliasi",
    roles: ["admin", "super_admin", "finance", "auditor"],
    items: [
      { href: "/arus-kas", icon: "💸", label: "Arus Kas", roles: ["admin", "super_admin", "finance"] },
      { href: "/rekonsiliasi-kas", icon: "🏦", label: "Cocokkan Mutasi Kas", roles: ["admin", "super_admin", "finance", "auditor"] },
    ],
  },
];



export default function Sidebar({ isOpen, onClose }) {
  const router = useRouter();
  const user = useCurrentUser();
  const userRole = user?.role;
  const userDapurId = user?.dapur_id;
  const [pendingReceiptCount, setPendingReceiptCount] = useState(null);
  const isSuperAdmin = user?.role === "super_admin";

  useEffect(() => {
    if (!userRole || !receiptRoles.includes(userRole)) return undefined;
    let active = true;
    poApi.pendingReceipts()
      .then(result => {
        if (active) setPendingReceiptCount(result.data.total || 0);
      })
      .catch(error => {
        console.error("Gagal memuat jumlah nota supplier tertunda", error);
        if (active) setPendingReceiptCount(null);
      });
    return () => { active = false; };
  }, [userRole, userDapurId, router.asPath]);

  const handleLogout = () => {
    localStorage.removeItem("access_token");
    localStorage.removeItem("user");
    if (onClose) onClose();
    router.push("/login");
  };

  const isActive = (href) => {
    if (href === "/") return router.pathname === "/";
    return router.pathname.startsWith(href);
  };

  const getInitials = (name) => {
    if (!name) return "U";
    return name.split(" ").map(n => n[0]).join("").toUpperCase().slice(0, 2);
  };

  const handleNavClick = () => {
    if (onClose) onClose();
  };

  return (
    <aside className={`sidebar ${isOpen ? "open" : ""}`}>
      <div className="sidebar-logo">
        <div style={{ display: "flex", alignItems: "center", gap: 10, flex: 1 }}>
          <img
            src="/logo koperasi.png"
            alt="Logo"
            style={{ width: 36, height: 36, objectFit: "contain", flexShrink: 0 }}
          />
          <div>
            <div className="sidebar-logo-text">KGRSN</div>
            <div className="sidebar-logo-sub">PO Management</div>
          </div>
        </div>
        {onClose && (
          <button className="sidebar-close-btn" onClick={onClose} aria-label="Close Menu">
            ✕
          </button>
        )}
      </div>

      <nav className="sidebar-nav">
        {menuGroups
          .filter(group => isSuperAdmin || !group.roles || (user && group.roles.includes(user.role)))
          .map((group) => {
            const visibleItems = group.items.filter(item => isSuperAdmin || !item.roles || (user && item.roles.includes(user.role)));
            if (visibleItems.length === 0) return null;
            return (
              <div key={group.label} className="sidebar-section">
                <div className="sidebar-section-label">{group.label}</div>
                {group.label === "Purchase Order" && receiptRoles.includes(userRole) && (
                  <div
                    role="note"
                    aria-label="Panduan alur PO"
                    style={{
                      margin: "4px 8px 10px",
                      padding: "10px 11px",
                      border: "1px solid #bfdbfe",
                      borderLeft: "3px solid #2563eb",
                      borderRadius: 8,
                      background: "#eff6ff",
                      color: "#1e3a8a",
                      fontSize: 11,
                      lineHeight: 1.45,
                    }}
                  >
                    <div style={{ fontWeight: 800, marginBottom: 4 }}>Panduan alur pengadaan</div>
                    <div>1. Jadwal PM &amp; pagu</div>
                    <div>2. Buat lalu approve PO</div>
                    <div>3. Catat nota di detail PO</div>
                    <div>4. Generate invoice</div>
                    {pendingReceiptCount > 0 && (
                      <div style={{ marginTop: 6, fontWeight: 700, color: "#b45309" }}>
                        {pendingReceiptCount} PO menunggu nota
                      </div>
                    )}
                    <Link
                      href={pendingReceiptCount > 0 ? "/#pending-receipt-queue" : "/po"}
                      onClick={handleNavClick}
                      style={{
                        display: "inline-block",
                        marginTop: 6,
                        color: "#1d4ed8",
                        fontWeight: 700,
                        textDecoration: "none",
                      }}
                    >
                      {pendingReceiptCount > 0 ? "Lihat antrean nota →" : "Buka daftar PO →"}
                    </Link>
                  </div>
                )}
                {visibleItems.map((item) => (
                  <Link
                    key={item.href}
                    href={item.href}
                    onClick={handleNavClick}
                    className={`sidebar-link ${isActive(item.href) ? "active" : ""}`}
                  >
                    <span className="sidebar-link-icon">{item.icon}</span>
                    {item.label}
                    {item.href === "/po" && userRole && receiptRoles.includes(userRole) && pendingReceiptCount > 0 && (
                      <span
                        className="badge badge-pending"
                        aria-label={`${pendingReceiptCount} PO menunggu konfirmasi nota`}
                        style={{ marginLeft: "auto" }}
                      >
                        {pendingReceiptCount}
                      </span>
                    )}
                  </Link>
                ))}
              </div>
            );
          })}


        {user?.role === "super_admin" || user?.role === "admin" ? (
          <div className="sidebar-section">
            <div className="sidebar-section-label">Admin</div>
            <Link
              href="/users"
              onClick={handleNavClick}
              className={`sidebar-link ${isActive("/users") ? "active" : ""}`}
            >
              <span className="sidebar-link-icon">👥</span>
              Manajemen User
            </Link>
            <Link
              href="/pengaturan"
              onClick={handleNavClick}
              className={`sidebar-link ${isActive("/pengaturan") ? "active" : ""}`}
            >
              <span className="sidebar-link-icon">⚙️</span>
              Pengaturan Sistem
            </Link>
          </div>
        ) : null}
      </nav>

      <div className="sidebar-bottom">
        <div className="sidebar-user">
          <div className="sidebar-user-avatar">
            {getInitials(user?.full_name || user?.username)}
          </div>
          <div style={{ flex: 1, minWidth: 0 }}>
            <div className="sidebar-user-name" style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
              {user?.full_name || user?.username || "User"}
            </div>
            <div className="sidebar-user-role">{user?.role}</div>
          </div>
          <button
            onClick={handleLogout}
            className="sidebar-link"
            style={{ padding: "4px 6px", width: "auto", color: "#ef4444" }}
            title="Logout"
          >
            🚪
          </button>
        </div>
      </div>
    </aside>
  );
}
