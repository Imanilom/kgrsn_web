"""
FastAPI - KGRSN PO Management System
Entry point aplikasi backend.
"""
from contextlib import asynccontextmanager
from fastapi import FastAPI, Depends, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from sqlalchemy.exc import OperationalError, DisconnectionError
from datetime import date
import os

from database import init_db, get_db, check_connection
from config import settings
import models, auth
from auth import hash_password
from routers.auth import router as auth_router
from routers.dapur import router as dapur_router
from routers.master import router as master_router
from routers.po import router as po_router
from routers.invoice import router as invoice_router
from routers.invoice_kendaraan import router as invoice_kendaraan_router
from routers.other import sj_router, rab_router, dashboard_router
from routers.jadwal_pm import router as jadwal_pm_router
from routers.realisasi import router as realisasi_router
from routers.rekap import router as rekap_router
from routers.supplier import router as supplier_router
from routers.hutang_piutang import hutang_router, piutang_router, operasional_router
from routers.rekap_pembelanjaan import router as rekap_pembelanjaan_router
from routers.laporan import router as laporan_router
from routers.tren_harga import router as tren_harga_router
from routers.config import router as config_router
from routers.belanja import router as belanja_router, sync_hutang_belanja_lunas, sync_po_and_invoice_from_belanja
from routers.rekonsiliasi_kas import router as rekonsiliasi_kas_router
from routers.reimbursement import router as reimbursement_router
from routers.database_backup import router as database_backup_router
from routers.analitik_dapur import router as analitik_dapur_router
from routers.notifikasi import router as notifikasi_router

@asynccontextmanager
async def lifespan(app: FastAPI):
    """Inisialisasi database dan buat user super_admin default jika belum ada."""
    init_db()

    db: Session = next(get_db())
    try:
        # Buat super_admin default jika belum ada
        if not db.query(models.User).filter(models.User.username == "admin").first():
            admin = models.User(
                username="admin",
                full_name="Super Administrator",
                hashed_password=hash_password("admin123"),
                role=models.UserRole.super_admin,
            )
            db.add(admin)
            db.commit()
            print("✅ Default super_admin created: admin / admin123")
            print("   ⚠️  HARAP GANTI PASSWORD setelah login pertama!")
        
        # Auto-sync status hutang supplier dengan transaksi belanja yang sudah lunas
        sync_hutang_belanja_lunas(db)
        db.commit()
    finally:
        db.close()
    yield

app = FastAPI(
    title="KGRSN PO Management System",
    version="1.0.0",
    description="Sistem manajemen Purchase Order multi-dapur",
    lifespan=lifespan,
)

# ── Static Files ──────────────────────────────────────────────────────────────
os.makedirs(settings.UPLOAD_DIR, exist_ok=True)
os.makedirs(settings.GENERATED_DIR, exist_ok=True)
app.mount("/uploads", StaticFiles(directory=settings.UPLOAD_DIR), name="uploads")
app.mount("/generated", StaticFiles(directory=settings.GENERATED_DIR), name="generated")

# ── Routers ───────────────────────────────────────────────────────────────────
app.include_router(auth_router,                prefix="/api/auth",                tags=["Auth & Users"])
app.include_router(dapur_router,               prefix="/api/dapur",               tags=["Dapur"])
app.include_router(master_router,              prefix="/api/master",              tags=["Master Item & Harga"])
app.include_router(po_router,                  prefix="/api/po",                  tags=["Purchase Order"])
app.include_router(realisasi_router,           prefix="/api/realisasi",           tags=["PO Realisasi"])
app.include_router(invoice_router,             prefix="/api/invoice",             tags=["Invoice"])
app.include_router(invoice_kendaraan_router,   prefix="/api/invoice-kendaraan",   tags=["Invoice Kendaraan"])
app.include_router(sj_router,                  prefix="/api/surat-jalan",         tags=["Surat Jalan"])
app.include_router(rab_router,                 prefix="/api/rab",                 tags=["RAB"])
app.include_router(dashboard_router,           prefix="/api/dashboard",           tags=["Dashboard"])
app.include_router(jadwal_pm_router,           prefix="/api/jadwal-pm",           tags=["Jadwal PM & Pagu"])
app.include_router(rekap_router,               prefix="/api/rekap",               tags=["Rekap Mingguan"])
# Fitur Baru
app.include_router(supplier_router,            prefix="/api/supplier",            tags=["Supplier"])
app.include_router(hutang_router,              prefix="/api/hutang",              tags=["Hutang Supplier"])
app.include_router(piutang_router,             prefix="/api/piutang",             tags=["Piutang Dapur"])
app.include_router(operasional_router,         prefix="/api/operasional",         tags=["Operasional Cost"])
app.include_router(rekap_pembelanjaan_router,  prefix="/api/rekap-pembelanjaan",  tags=["Rekap Pembelanjaan"])
app.include_router(laporan_router,             prefix="/api/laporan",             tags=["Laporan Keuangan"])
app.include_router(tren_harga_router,          prefix="/api/tren-harga",          tags=["Tren Harga & Analitik"])
app.include_router(config_router,              prefix="/api/config",              tags=["Konfigurasi System"])
app.include_router(belanja_router,             prefix="/api/belanja",             tags=["Transaksi Belanja"])
app.include_router(rekonsiliasi_kas_router,    prefix="/api/rekonsiliasi-kas",    tags=["Rekonsiliasi Kas"])
app.include_router(reimbursement_router,       prefix="/api/reimbursement",       tags=["Reimbursement"])
app.include_router(database_backup_router,     prefix="/api",                     tags=["Database Backup"])
app.include_router(analitik_dapur_router,       prefix="/api/analitik-dapur",      tags=["Analitik Dapur & Studi Banding"])
app.include_router(notifikasi_router,          prefix="/api/notifikasi",          tags=["Notifikasi"])


# ── Startup/Lifespan ──────────────────────────────────────────────────────────
# (Dipindah ke lifespan event handler di atas)



@app.get("/")
def root():
    return {
        "name": "KGRSN PO Management System",
        "version": "1.0.0",
        "status": "running",
        "docs": "/docs",
    }


@app.get("/health")
def health_check():
    db_ok = check_connection()
    return {
        "status": "healthy" if db_ok else "degraded",
        "database": "connected" if db_ok else "disconnected",
    }


@app.exception_handler(OperationalError)
async def db_operational_error_handler(request: Request, exc: OperationalError):
    """Return a clear 503 for database failures and lock contention."""
    original_args = getattr(exc.orig, "args", ())
    database_error_code = original_args[0] if original_args else None
    if database_error_code in (1205, 1213):
        return JSONResponse(
            status_code=503,
            content={
                "detail": (
                    "Database sedang memproses perubahan lain. "
                    "Tunggu sebentar, muat ulang, lalu coba lagi."
                ),
                "error": "database_busy",
            },
        )
    return JSONResponse(
        status_code=503,
        content={
            "detail": "Database sedang tidak tersedia, coba beberapa saat lagi.",
            "error": "database_unavailable",
        },
    )


@app.exception_handler(DisconnectionError)
async def db_disconnection_error_handler(request: Request, exc: DisconnectionError):
    """Tangani koneksi DB yang terputus tiba-tiba."""
    return JSONResponse(
        status_code=503,
        content={
            "detail": "Koneksi database terputus, coba beberapa saat lagi.",
            "error": "database_disconnected",
        },
    )

# Wrap the completed application so CORS headers are also added to unhandled
# exception responses generated by Starlette's outer ServerErrorMiddleware.
app = CORSMiddleware(
    app=app,
    allow_origins=[
        "http://localhost:3000",
        "http://kgrsn.site",
        "https://kgrsn.site",
        "https://www.kgrsn.site",
        "https://api.kgrsn.site",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

if __name__ == "__main__":
    import uvicorn
    # Jalankan server uvicorn pada port 8000
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
