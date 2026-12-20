# Dokumentasi Sistem KGRSN

Dokumen ini menjelaskan arsitektur, struktur direktori, modul, fungsi utama, alur proses, konfigurasi, dan cara menjalankan aplikasi KGRSN berdasarkan source code yang ada di repository. Dokumentasi ini berfokus pada source project; file hasil build, dependency lokal, data upload, dan PDF hasil generate bukan bagian dari daftar modul.

## 1. Ringkasan Sistem

KGRSN adalah aplikasi manajemen pengadaan dan keuangan operasional multi-dapur. Sistem menangani data master, jadwal/pagu, Purchase Order (PO), realisasi, pembelian, invoice, supplier, hutang-piutang, kas, laporan, dan analitik harga.

Komponen utama:

| Komponen | Teknologi | Tanggung jawab |
|---|---|---|
| Frontend | Next.js 16, React 19, Axios, Recharts | Antarmuka pengguna, halaman operasional, dashboard, dan visualisasi |
| Backend utama | FastAPI, SQLAlchemy, Pydantic | API aplikasi dan logika bisnis utama |
| Database | MySQL 8 | Penyimpanan data transaksional dan master |
| Backend migrasi | Go, `database/sql`, GORM | Fondasi migrasi; saat ini menyediakan health, login, profil, dan baca PO |
| Gateway WhatsApp | Node.js, Express, `whatsapp-web.js` | Pengiriman pesan WhatsApp melalui sesi Web |
| Reverse proxy | Nginx (contoh konfigurasi) | Meneruskan trafik domain ke frontend atau API |
| Deployment lokal/server | Docker Compose | Menjalankan MySQL, backend, frontend, dan bot |

Alur umum:

```text
Browser
  └── Next.js frontend (:3000)
        ├── REST API /api/* ──> FastAPI (:8000) ──> MySQL
        └── (integrasi bot bila digunakan) ──> WhatsApp gateway (:3001)

Go backend (:8080) ──> MySQL yang sama (fitur migrasi terbatas)
Nginx ──> frontend dan/atau FastAPI
```

FastAPI adalah backend yang saat ini memuat sebagian besar modul bisnis. Backend Go berdiri sendiri dan belum menggantikan endpoint FastAPI secara menyeluruh.

## 2. Struktur Repository

```text
.
├── backend/                 # API utama FastAPI dan domain bisnis
│   ├── routers/             # Endpoint REST berdasarkan domain
│   ├── services/            # Pembuatan dokumen, impor, analitik, dan utilitas domain
│   ├── tests/               # Test backend Python
│   ├── generated/            # Dokumen keluaran backend
│   ├── uploads/              # File yang diunggah ke backend
│   ├── main.py               # Pembuatan aplikasi dan registrasi router
│   ├── models.py             # ORM SQLAlchemy dan enum domain
│   ├── schemas.py            # Request/response Pydantic
│   ├── database.py           # Engine, session, bootstrap dan migrasi ringan
│   ├── config.py             # Pengaturan aplikasi
│   └── auth.py               # Password, JWT, pengguna aktif, dan aturan role
├── backend-go/               # Backend Go pada tahap migrasi/fondasi
│   ├── handlers/             # Handler HTTP
│   └── models/               # Model Go yang memetakan tabel MySQL
├── frontend/                 # Aplikasi web Next.js Pages Router
│   ├── pages/                 # Halaman dan route UI
│   ├── components/            # Layout dan komponen bersama
│   ├── lib/                   # Klien API dan helper frontend
│   ├── styles/                # CSS
│   └── public/                # Aset statis
├── wa-bot/                   # Gateway WhatsApp berbasis Express
├── generated/                 # Direktori keluaran dokumen tingkat repository
├── uploads/                  # Direktori upload tingkat repository
├── docker-compose.yml        # Definisi layanan lokal/server
├── nginx.conf.example        # Contoh reverse proxy Nginx
└── DOKUMENTASI.md            # Dokumen ini
```

Repository juga berisi script bantu di root dan backend, sejumlah file scratch/eksperimen, backup, serta file spreadsheet. Script/file tersebut tidak didaftarkan sebagai modul runtime utama kecuali disebut di bawah.

## 3. Backend Python (FastAPI)

### 3.1 Entry point dan lifecycle

`backend/main.py` membentuk aplikasi FastAPI:

- Mendaftarkan router domain dengan prefix `/api/...`.
- Menyediakan `/` untuk informasi nama/versi/status dan tautan dokumentasi API.
- Menyediakan `/health` yang memeriksa konektivitas database.
- Menyajikan file statis upload pada `/uploads` dan hasil generate pada `/generated`.
- Menginisialisasi database saat startup.
- Membuat akun `super_admin` bootstrap jika belum ada. Kredensial bootstrap harus segera diganti dan tidak boleh dipakai untuk deployment publik.
- Tidak menyinkronkan atau membuat pembayaran hutang pada startup; sinkronisasi hanya lewat aksi API yang eksplisit.
- Mengubah error koneksi SQLAlchemy menjadi respons HTTP 503 yang informatif.
- Mengatur CORS untuk origin aplikasi yang ditentukan di source.

Dokumentasi interaktif FastAPI biasanya tersedia di `/docs`, dan OpenAPI di `/openapi.json`.

### 3.2 Konfigurasi dan koneksi database

`backend/config.py` memuat pengaturan dari environment dan file `.env`:

- `DB_HOST`, `DB_PORT`, `DB_USER`, `DB_PASSWORD`, `DB_NAME`
- `SECRET_KEY`, `ALGORITHM`, `ACCESS_TOKEN_EXPIRE_MINUTES`
- `UPLOAD_DIR`, `GENERATED_DIR`
- tarif porsi dan margin default
- identitas perusahaan dan lokasi logo pada dokumen

`DATABASE_URL` dirakit untuk MySQL melalui PyMySQL. Nilai rahasia harus diberikan melalui environment/secret manager; jangan mengandalkan nilai contoh di source atau compose.

`backend/database.py` mengelola SQLAlchemy engine, connection pool, `SessionLocal`, dependency `get_db()`, dan `init_db()`. Pada startup, `init_db()` membuat tabel yang belum tersedia dan menjalankan migrasi kompatibilitas tertentu. Database tetap menjadi sumber kebenaran bersama bagi aplikasi Python dan Go. Backend Go secara eksplisit tidak melakukan migrasi schema otomatis.

Migrasi kompatibilitas yang tampak dalam source mencakup kolom legacy invoice kendaraan, arah dan relasi mutasi kas, urutan detail PO/invoice, enum role, informasi pembelian PO otomatis, supplier per baris PO, serta penyesuaian tanggal hutang/estimasi PO. Perubahan skema produksi sebaiknya tetap diaudit dan dicadangkan terlebih dahulu.

### 3.3 Autentikasi dan otorisasi

`backend/auth.py` menyediakan:

- Hash dan verifikasi password bcrypt.
- Pembuatan dan decoding JWT.
- Dependency untuk memperoleh pengguna aktif dari token Bearer.
- Dependency pemeriksaan role dan aturan akses khusus beberapa role.
- Helper role seperti admin, finance, akuntan/operator.

Role yang digunakan model mencakup `super_admin`, `admin`, `admin_koperasi`, `auditor`, `finance`, `akuntan`, `operator`, dan `dapur`. Batas akses tidak hanya ditentukan menu frontend: backend menerapkan aturan akses pada request untuk role tertentu. Sidebar frontend adalah pengaturan visibilitas UX, bukan pengganti otorisasi server.

Endpoint autentikasi di `/api/auth`:

- `POST /login`
- `GET /me`
- `GET /users`
- `POST /users`
- `PUT /users/{user_id}`
- `DELETE /users/{user_id}`

### 3.4 Peta router dan fungsi bisnis

Semua router di bawah didaftarkan oleh `backend/main.py`. Prefix endpoint ditulis lengkap:

| Prefix | File router | Fungsi/modul |
|---|---|---|
| `/api/dapur` | `routers/dapur.py` | CRUD dapur/unit operasional. |
| `/api/master` | `routers/master.py` | Master item dan master harga; operasi batch/bulk juga tersedia. |
| `/api/po` | `routers/po.py` | Daftar dan detail PO, pembuatan/perubahan, approval, detail baris, rekomendasi, sinkronisasi harga, health/budget, bukti penerimaan supplier, dan PDF marketlist/rekap. |
| `/api/realisasi` | `routers/realisasi.py` | Realisasi PO, detail realisasi, submit, approve/reject, generate invoice, dan pemindahan jadwal. |
| `/api/invoice` | `routers/invoice.py` | Invoice dari PO, detail dan urutan item, status bayar, margin, rekap/tracking, unduhan PDF. |
| `/api/invoice-kendaraan` | `routers/invoice_kendaraan.py` | Invoice kendaraan beserta detail, status pembayaran, dan PDF. |
| `/api/surat-jalan` | `routers/other.py` (`sj_router`) | Pembuatan surat jalan dari PO, informasi penerimaan, dan unduhan. |
| `/api/rab` | `routers/other.py` (`rab_router`) | Pengelolaan RAB (Rencana Anggaran Biaya). |
| `/api/dashboard` | `routers/other.py` (`dashboard_router`) | KPI/tren keuangan bersama (`financial-summary`) dengan filter tanggal/dapur, serta endpoint legacy PO. |
| `/api/jadwal-pm` | `routers/jadwal_pm.py` | Jadwal PM, input tunggal/bulk, pemeriksaan pagu dan ringkasan mingguan. |
| `/api/rekap` | `routers/rekap.py` | Rekap mingguan, preview, generate/download invoice, dan penghapusan rekap. |
| `/api/supplier` | `routers/supplier.py` | Data supplier, impor Excel, dan ringkasan hutang supplier. |
| `/api/hutang` | `routers/hutang_piutang.py` (`hutang_router`) | Hutang supplier, ringkasan, pencatatan pembayaran, bukti pembayaran, dan penghapusan. |
| `/api/piutang` | `routers/hutang_piutang.py` (`piutang_router`) | Piutang dapur, ringkasan, dan pencatatan pembayaran. |
| `/api/operasional` | `routers/hutang_piutang.py` (`operasional_router`) | Biaya operasional/overhead: baca, tambah, ubah, dan hapus. |
| `/api/rekap-pembelanjaan` | `routers/rekap_pembelanjaan.py` | Rekap belanja otomatis/manual, detail, pencatatan hutang, PDF. |
| `/api/laporan` | `routers/laporan.py` | Laporan pembelanjaan, margin, operasional, hutang-piutang, laba-rugi, ringkasan, RAB mingguan akuntan, dan rekonsiliasi total. Laba-rugi/margin/ringkasan mendukung `dapur_ids`, `group_by`, dan `custom_groups`. |
| `/api/tren-harga` | `routers/tren_harga.py` | Riwayat dan dashboard harga, HET, impor Excel, forecast, serta harga item tunggal/batch. |
| `/api/config` | `routers/config.py` | Baca dan ubah konfigurasi sistem yang tersimpan di database. |
| `/api/belanja` | `routers/belanja.py` | Transaksi pembelian, pencocokan item ke PO, alokasi ke PO, pembayaran, ringkasan harian, dan konsolidasi hutang. |
| `/api/rekonsiliasi-kas` | `routers/rekonsiliasi_kas.py` | Impor mutasi bank/kas, auto-match, kandidat transaksi belanja, referensi PO per supplier dalam minggu mutasi jika transaksi tidak ditemukan, match/unmatch, dan ringkasan arus kas. |
| `/api/reimbursement` | `routers/reimbursement.py` | Reimbursement dan unggah bukti. |
| `/api` | `routers/database_backup.py` | Ekspor dan impor backup database melalui `/export` dan `/import`. |
| `/api/analitik-dapur` | `routers/analitik_dapur.py` | Analisis dapur, overbudget, bahan baku, dan komparasi antar dapur. |
| `/api/notifikasi` | `routers/notifikasi.py` | Daftar notifikasi, tandai satu dibaca, dan tandai semua dibaca. |

Modul lain di `routers/`:

- `routers/analitik_dapur.py.bak`: salinan/backup kode, bukan router yang didaftarkan.
- `routers/database_backup.py`: fitur backup seperti dijelaskan di atas.
- `routers/other.py`: mengelompokkan router surat jalan, RAB, dan dashboard.

Daftar endpoint terperinci dan tipe request/response paling akurat dapat dilihat dari OpenAPI aplikasi di `/docs`; tabel ini merangkum cakupan domain, bukan kontrak lengkap setiap field dan aturan validasi.

### 3.4.1 Purchase Order (PO) secara rinci

PO adalah dokumen rencana pengadaan untuk satu dapur pada tanggal tertentu. Pemodelan utamanya berada di `PurchaseOrder` dan `PODetail` (`backend/models.py`); kontrak input/output di `POCreate`, `POUpdate`, `PODetailCreate`, `PODetailUpdate`, dan `POOut` (`backend/schemas.py`).

**Data PO dan detail**

- Header PO menyimpan nomor unik, dapur, tanggal PO/tanggal kirim, status, jenis PO, total, informasi jumlah penerima manfaat (PM) kecil/besar dan pagunya, catatan, pembuat, serta pihak/waktu approval.
- Jenis PO `bahan_baku` terikat pada perhitungan pagu; `ops` adalah PO operasional yang dikecualikan dari validasi pagu mingguan pada pembuatan PO.
- Baris PO mengacu pada item master bila sudah dipetakan, tetapi dapat mempertahankan `nama_item_raw` dan `item_id` kosong untuk item yang belum dipetakan. Baris juga menyimpan supplier (opsional), urutan tampilan, qty, satuan, harga beli (`harga_satuan`), harga jual, subtotal, dan catatan.
- `total_nilai` PO digunakan sebagai nilai tagihan/harga jual dalam beberapa proses sinkronisasi; `subtotal` baris pada proses pembuatan awal dihitung dari qty × harga beli. Setelah sinkronisasi belanja, total PO dihitung ulang dari qty × harga jual. Karena itu nilai PO dan nilai pembelian aktual bukan konsep yang sama.
- Nomor PO dibuat dengan helper penomoran di `routers/po.py`; aplikasi juga menolak nomor duplikat.

**Siklus status dan aturan edit**

Status yang didefinisikan model: `draft`, `approved`, `delivered`, `invoiced`, `cancelled`.

1. PO dibuat dalam kondisi `draft`. Untuk `bahan_baku`, tanggal dan dapur harus memiliki Jadwal PM; sistem juga memeriksa limit pagu mingguan sebelum menerima total PO. Akun operator/akuntan dibatasi pada dapurnya sendiri.
2. Baris baru hanya dapat ditambahkan saat PO draft; penghapusan baris juga mensyaratkan PO draft. Pengubahan baris dan pengurutan menolak PO cancelled, tetapi implementasi endpoint-nya tidak secara konsisten membatasi keduanya ke draft. Pengubahan detail dapat memperbarui harga master dan invoice draft terkait. Menambah item dapat membuat/mencari item manual dan menggunakan harga master aktif sebagai fallback harga jual.
3. Approval hanya dapat dilakukan admin/super-admin dan hanya dari `draft`. Harga jual disinkronkan dari Master Harga. Supplier dan harga beli boleh dilengkapi ketika nota dicatat; item yang suppliernya belum diketahui tidak dibuatkan estimasi sampai supplier dipilih.
4. Saat approval, layanan hutang supplier membuat transaksi belanja dan hutang **estimasi** per supplier untuk sisa qty yang belum punya alokasi. Harga rencana yang belum tersedia disimpan sebagai estimasi nol, bukan dianggap harga aktual; nota aktual tetap harus memuat harga dari bukti pembelian.
5. Setelah approval, header PO tidak lagi dapat diedit melalui endpoint update header. Penerimaan aktual, surat jalan, realisasi, dan invoice dikelola lewat endpoint terkait. Catatan implementasi: kebijakan endpoint detail tidak sepenuhnya seragam—tambah/hapus mensyaratkan draft, sedangkan update/reorder hanya mengecualikan PO cancelled. Karena perubahan ini berpengaruh ke harga dan dokumen terkait, operasional sebaiknya memperlakukan PO approved sebagai terkunci kecuali melalui alur koreksi yang memang diizinkan.
6. Menghapus PO draft umumnya membatalkan (status menjadi `cancelled`); PO yang sudah cancelled dapat dihapus permanen. PO approved memerlukan parameter `permanent=true` dan hanya dapat dihapus bila belum memiliki invoice/surat jalan/realisasi, pembelian/nota aktual, pembayaran hutang, atau rekonsiliasi kas yang mengunci riwayat. Penghapusan detail PO juga dikunci setelah PO bukan draft.

**Endpoint PO**

| Method dan path | Fungsi |
|---|---|
| `GET /api/po/` | Daftar berhalaman; filter dapat mencakup dapur, status, tanggal, jenis PO, pencarian nomor. Operator/akuntan dibatasi ke dapur yang terpasang di akun. |
| `POST /api/po/` | Buat header dan detail PO sekaligus; validasi dapur, jadwal PM (selain ops), nomor duplikat, supplier aktif, serta pagu mingguan. |
| `GET /api/po/{po_id}` | Ambil detail PO. |
| `PUT /api/po/{po_id}` | Ubah metadata PO draft. |
| `POST /api/po/{po_id}/approve` | Approval; menyinkronkan harga jual, membuat estimasi dari data supplier/harga yang tersedia, lalu menyimpan approver dan waktu approval. Supplier dan harga aktual dapat dilengkapi saat nota dicatat. |
| `POST /api/po/{po_id}/details`, `PUT /api/po/details/{detail_id}`, `DELETE /api/po/details/{detail_id}` | Tambah/hapus mensyaratkan draft; update menolak PO cancelled tetapi tidak secara eksplisit mensyaratkan draft. Update menghitung ulang subtotal, dapat menyinkronkan Master Harga dan invoice draft. |
| `PUT /api/po/{po_id}/details/reorder` | Simpan urutan baru untuk PO non-cancelled; ID yang dikirim harus persis seluruh detail PO, tanpa hilang/duplikat. |
| `GET /api/po/verify-jadwal/{dapur_id}/{tanggal_po}` | Periksa ketersediaan jadwal PO. |
| `GET /api/po/budget-breakdown/{dapur_id}` | Rincian alokasi/pagu dapur. |
| `POST /api/po/recommendations` | Rekomendasi qty berdasarkan Jadwal PM dan histori transaksi belanja aktual hingga 365 hari; memperhitungkan porsi kecil/besar dan membatasi rekomendasi dengan sisa pagu mingguan. Output menyertakan sumber prediksi/jumlah observasi. |
| `GET /api/po/supplier-recommendations` | Rekomendasi supplier item untuk dapur/tanggal berdasarkan layanan rekomendasi supplier. |
| `GET /api/po/{po_id}/belanja-status` | Qty rencana, qty teralokasi, sisa dan persentase pembelian per baris. |
| `GET /api/po/health`, `GET /api/po/{po_id}/health` | Pemeriksaan konsistensi pembelian, invoice, piutang, dan alokasi terhadap PO. |
| `POST /api/po/{po_id}/sync-harga`, `POST /api/po/sync-all-harga` | Sinkronisasi harga jual PO dari Master Harga. |
| `GET /api/po/{po_id}/supplier-receipts` | Lihat transaksi estimasi/nota per supplier dan item yang belum terselesaikan. |
| `POST /api/po/{po_id}/supplier-mappings` | Petakan supplier item; PO harus draft, supplier aktif, dan item sudah dapat dikenali di master. Pemetaan disimpan per dapur-item. |
| `POST /api/po/{po_id}/supplier-preferences` | Ubah supplier default item untuk PO berikutnya pada dapur tersebut; PO dan transaksi yang sedang dibuka tetap memakai supplier sebelumnya. |
| `POST /api/po/{po_id}/supplier-receipts` | Konfirmasi nota supplier terhadap estimasi; mengubah transaksi/hutang ke angka aktual dan memicu sinkronisasi harga. PO harus approved/delivered/invoiced. |
| `POST /api/po/{po_id}/supplier-receipts/partial`, `POST /api/po/{po_id}/supplier-receipts/final` | Simpan nota sebagian atau final secara terpisah per supplier; tanggal belanja mengikuti tanggal nota, sedangkan jatuh tempo mengikuti terms supplier. Keputusan qty kurang dapat berupa batal (qty PO disesuaikan), menyusul, pindah ke PO draft, atau tidak dibeli karena stok gudang (qty PO tetap). |
| `GET /api/po/pending-receipts` | Daftar PO approved dengan supplier yang belum final, termasuk umur nota dan nilai estimasi; filter dapur/tanggal tersedia. |
| `POST /api/po/price-impact/apply` | Admin/super-admin menerapkan harga beli aktual ke PO berikutnya yang dipilih, hanya untuk baris yang masih terbuka; hutang estimasi dihitung ulang dan perubahan diaudit. |
| `POST /api/po/{po_id}/sync-sales-prices` | Admin/super-admin secara eksplisit menyinkronkan harga jual item terpilih dari Master Harga; tidak dijalankan otomatis dari harga beli. |
| `GET /api/po/marketlist/pdf`, `GET /api/po/rekap/pdf`, `POST /api/po/bulk-pdf` | Membuat/unduh marketlist harian, rekap PO per supplier/hari atau supplier/minggu, dan rekap PDF PO. |
| `DELETE /api/po/{po_id}?permanent={true\|false}` | Batalkan atau hapus permanen dengan pemeriksaan dependensi transaksi. |

**Konfirmasi supplier setelah approval**

- Supplier baris PO dapat berasal dari pilihan langsung pada detail, pemetaan dapur-item, atau supplier yang diketahui dari Master Harga. Supplier yang belum diketahui dapat dipilih pada panel nota setelah approval; estimasi untuk item tersebut baru dibuat setelah supplier dipilih.
- Transaksi estimasi otomatis memakai tanggal PO, qty sisa, supplier, harga beli yang tersedia, serta terms pembayaran supplier untuk tanggal jatuh tempo. Jika harga rencana belum tersedia, estimasi bernilai nol dan harus diganti dengan harga nota saat pencatatan aktual. Transaksi ditandai melalui `auto_po_id` dan belum dianggap nota aktual sebelum `receipt_confirmed_at` terisi.
- Konfirmasi mencakup seluruh baris PO yang ditangani supplier. Baris yang tidak diterima harus tetap dikirim dengan qty nol; item tambahan di luar rencana boleh dicatat dengan nama. Sistem memisahkan qty yang masih masuk rencana ke `BelanjaPOAlokasi` dan kelebihan/item tambahan ke `BelanjaPOTambahan`.
- Penerimaan dapat disimpan sebagian berkali-kali, dan status/waktu nota setiap supplier berdiri sendiri. Qty nota adalah tambahan penerimaan pada catatan tersebut; qty kurang dapat difinalisasi/batal (qty PO disesuaikan), dibiarkan menyusul, dipindah ke PO draft, atau ditutup karena stok tersedia di gudang tanpa mengubah qty PO. Baris alokasi lama tetap disimpan sebagai histori.
- Konfirmasi memperbarui tanggal belanja ke tanggal nota, nomor nota, total aktual, waktu/status penerimaan, serta jumlah/sisa/status hutang berdasarkan terms supplier. Nilai nota yang lebih kecil dari pembayaran hutang yang sudah tercatat ditolak untuk mencegah kelebihan bayar tak tertangani.
- Stepper di detail PO menunjukkan pagu, status draft/approved, progres konfirmasi supplier, dan invoice. Widget dashboard serta badge navigasi menampilkan nota tertunda.
- Harga beli aktual dapat menghasilkan daftar PO draft/approved berikutnya pada dapur dan supplier yang sama. Hanya PO yang belum dikonfirmasi dapat dipilih untuk propagasi; `PerubahanHargaLog` menyimpan harga lama/baru, nota/transaksi sumber, PO, dan pengguna. Harga jual tidak pernah berubah otomatis. Peringatan margin memakai konfigurasi `margin_min_persen` (default 15%); sinkronisasi jual dari Master Harga adalah aksi manual admin.
- Invoice dapat dibuat ketika ada supplier tertunda hanya melalui persetujuan eksplisit `allow_pending_receipts`; sistem memberi peringatan jumlah supplier yang belum konfirmasi. Invoice draft diselaraskan dengan penerimaan susulan, sedangkan invoice paid tidak disentuh.

**Frontend PO**

- `/po` menampilkan daftar/status, filter dan generator PDF: marketlist harian, rekap supplier per hari (supplier → dapur → item), atau rekap mingguan satu supplier (hari → dapur → item). Rekap menggunakan tanggal PO dan minggu Minggu–Sabtu; PO cancelled dikecualikan.
- `/po/[id]` menampilkan stepper, progres nota per supplier, input nota sebagian/final, keputusan qty kurang termasuk stok gudang dengan qty PO tetap, dan dialog dampak perubahan harga.
- Di `/po/[id]`, supplier default item dapat diubah khusus untuk dapur tersebut; pemetaan ini menjadi prioritas rekomendasi supplier untuk PO baru tanpa mengubah PO/transaksi yang sedang berjalan.
- `/po/create` membuat PO manual, memilih item/supplier, menampilkan data harga dan rekomendasi, serta mengirim request pembuatan PO. Pagu mingguan/Jadwal PM ditampilkan live bersama nilai sisa setelah keranjang PO; sistem memberi peringatan sebelum submit bila pagu terlampaui.
- `/po/import` memproses input tabel menjadi PO berdasarkan tanggal/dapur dan mengecek jadwal sebelum membuat PO.
- **Pemeriksaan PO & pembelian** tersedia di `/po/pemeriksaan` untuk admin dan finance; ringkasan PO tanpa invoice, selisih invoice, serta transaksi belum terpetakan tidak lagi dimuat di daftar PO. Daftar transaksi dapat ditelusuri per halaman.
- **Alur transaksi belanja dari PO ada di halaman detail `/po/[id]`**: pada item yang masih bersisa, pilih **Catat nota** bila supplier tersedia. Untuk PO lama yang belum memiliki estimasi nota, pilih **Siapkan pencatatan nota**. Jika pembelian sudah pernah diinput sebagai transaksi, pilih **Cocokkan transaksi** pada item dan perbaiki alokasinya terlebih dahulu agar pembelian tidak tercatat dua kali. Form nota memakai tanggal nota sebenarnya; PO yang tanggalnya sudah lewat tetap dapat dicatat. Nota dapat dicatat bertahap pada tanggal berbeda; keputusan qty kurang dan propagasi harga ditangani dalam alur yang sama. Estimasi transaksi dan hutang dibuat saat approval PO—bukan melalui tombol create transaksi pada daftar `/po`. Estimasi disinkronkan dengan sisa PO setelah pembelian aktual dialokasikan; estimasi tanpa sisa ditampilkan sebagai tidak aktif, dan nota tidak dapat dimasukkan ulang untuk baris yang sudah terpenuhi. Estimasi lama yang memiliki pembayaran atau mutasi kas tidak dikoreksi otomatis dan perlu pemeriksaan admin.
- Gunakan **`/belanja/create`** sebagai jalur sekunder untuk pembelian gabungan lintas PO. Mode **Pilih PO dulu** dapat mengisi item/supplier dan alokasi otomatis dari PO draft terpilih. Untuk satu PO approved, input nota tetap dilakukan dari halaman detail PO agar tidak membuat alokasi ganda.
- API frontend terpusat di `poApi` pada `frontend/lib/api.js`; komponen halaman memakai endpoint di atas, bukan mengakses database langsung.

### 3.4.2 Transaksi Belanja secara rinci

Transaksi belanja merekam **pembelian aktual dari supplier**, tidak sekadar rencana PO. Entitas header `TransaksiBelanja` dapat memiliki banyak `TransaksiBelanjDetail`; satu baris belanja dapat dialokasikan ke lebih dari satu detail PO.

**Struktur relasi pembelian**

```text
TransaksiBelanja
  └── TransaksiBelanjDetail (item aktual, qty, harga beli, subtotal)
        ├── BelanjaPOAlokasi (bagian qty yang memenuhi PODetail tertentu)
        └── BelanjaPOTambahan (bagian pembelian tambahan yang tetap dikaitkan ke PO)
```

- Header menyimpan nomor/tanggal, supplier ID atau nama supplier, total transaksi, status (`draft`, `sebagian`, `lunas`), catatan, pembuat, referensi hutang, dan referensi PO otomatis/nota.
- Detail mencatat item master (opsional), nama item, satuan, qty aktual, harga beli aktual, dan subtotal.
- `BelanjaPOAlokasi` menghubungkan baris transaksi ke `po_id` dan `po_detail_id` serta menyimpan qty/harga/subtotal alokasi. `BelanjaPOTambahan` dipakai untuk barang tambahan yang bersumber dari PO tetapi bukan qty yang direncanakan pada satu baris PO.
- Satu form belanja bisa berisi beberapa supplier. Backend mengelompokkan detail berdasarkan supplier efektif lalu membuat satu transaksi terpisah per supplier; respons pembuatan menyertakan daftar transaksi hasil pemecahan.
- Penomoran transaksi menggunakan helper `BLJ/tahun/bulan/urutan`; hutang otomatis memakai pola `HT/tahun/bulan/urutan`.

**Validasi alokasi**

Saat membuat atau mengedit transaksi, backend mengecek bahwa qty beli positif, harga tidak negatif, qty alokasi tiap baris positif, dan **jumlah alokasi harus sama persis dengan qty beli**. Dengan demikian setiap unit pembelian harus ditautkan ke baris PO rencana atau dicatat sebagai pembelian tambahan yang terkait PO; pembelian bebas tanpa alokasi bukan jalur normal endpoint ini.
Qty transaksi dan alokasi mencatat pembelian aktual dan tidak otomatis mengubah qty rencana pada detail PO. Jika qty PO 5 tetapi hanya 2 yang dibeli karena 3 sudah tersedia di gudang, catat qty aktual 2; untuk PO approved, finalisasi nota dari detail PO dengan keputusan **Tidak dibeli (stok gudang; PO tetap)** agar sisa 3 tercatat selesai tanpa mengurangi qty PO.

Untuk alokasi baris PO, sistem juga memvalidasi bahwa:

- PO dan detail PO ada, ID PO cocok dengan PO pemilik baris, serta PO tidak cancelled.
- Item transaksi (bila memiliki `item_id`) cocok dengan item baris PO bila keduanya sudah dipetakan.
- Detail PO tidak dialokasikan ke dua PO berbeda.
- Total qty yang diminta tidak melebihi qty PO yang masih tersisa setelah memperhitungkan alokasi transaksi lain. Saat edit, alokasi transaksi yang sedang diedit dikecualikan dari hitungan existing.
- Baris PO dikunci saat validasi dengan `FOR UPDATE` untuk mengurangi risiko dua request bersamaan memakai sisa qty yang sama.

**Perubahan harga dan sinkronisasi**

`sync_po_and_invoice_from_belanja()` adalah jalur sinkronisasi utama setelah transaksi dibuat, diedit, dihapus, atau nota estimasi dikonfirmasi. Ia menerima daftar PO terdampak dan:

1. Menghitung harga beli aktual rata-rata tertimbang per baris PO dari jumlah subtotal alokasi dibagi jumlah qty alokasi.
2. Memperbarui harga beli baris PO. Harga jual tidak diganti dengan biaya aktual; harga jual yang ada dipertahankan, dengan fallback ke Master Harga aktif atau harga beli jika belum tersedia.
3. Menghitung ulang nilai PO dari qty × harga jual.
4. Memperbarui harga beli aktif di Master Harga sesuai pembelian aktual, tanpa otomatis mengganti harga jual manual.
5. Memperbarui harga beli pada detail invoice terkait. Invoice yang sudah `paid` tidak disentuh; invoice resmi non-draft hanya menerima pembaruan harga beli internal, sedangkan invoice draft dapat menerima pembaruan harga jual/subtotal bila belum memiliki harga jual yang ditetapkan.
6. Menyelaraskan harga dan subtotal pada detail realisasi, beserta invoice draft yang terkait realisasi.

Penghitungan riwayat rekomendasi PO dan health membedakan transaksi estimasi otomatis yang belum dikonfirmasi dari transaksi aktual. Progress endpoint `belanja-status` pada PO menghitung alokasi yang tersimpan; untuk membaca kualitas/konsistensi data lebih luas gunakan endpoint health.

Invoice draft dapat dibuat sebelum semua nota masuk hanya setelah pengguna menyetujui peringatan `X supplier belum konfirmasi`. Nota susulan menyelaraskan draft secara otomatis; invoice paid tidak diperbarui.

**Hutang dan status pembayaran**

- `POST /api/belanja/` menerima tanggal, supplier umum/opsional, catatan, status lunas, dan array detail beserta alokasi. Bila `is_lunas=false` dan supplier tersedia, backend membuat `HutangSupplier` otomatis dengan jatuh tempo default tiga hari setelah tanggal belanja.
- `POST /api/belanja/{id}/bayar` menandai transaksi lunas dan, jika terkait hutang, mencatat pelunasan sisa hutang ke `PembayaranHutang`.
- Mengedit belanja menghitung ulang detail/total/alokasi dan menyelaraskan hutang: perubahan status ke lunas melunasi sisa hutang; tetap belum lunas memperbarui jumlah dan sisa, selama total baru tidak lebih kecil daripada jumlah yang sudah dibayar.
- Menghapus belanja juga menghapus catatan hutang dan pembayaran turunannya bila ada, menghapus alokasi, lalu menyelaraskan ulang PO/invoice terkait. Karena penghapusan bersifat korektif dan berdampak ke rekonsiliasi serta laporan, gunakan dengan hati-hati.
- Sinkronisasi status hutang-belanja tidak berjalan saat startup dan tidak membuat riwayat pembayaran. Aksi sinkronisasi hanya memperbaiki status/sisa yang terbukti dari total BLJ tertaut dan ledger pembayaran; kasus lain perlu pemeriksaan manual.
- `/api/belanja/konsolidasi-hutang` menggabungkan BLJ belum lunas ke satu hutang; BLJ lunas ditolak agar tidak menjadi hutang baru dengan status transaksi yang menyesatkan.
- `GET /api/laporan/rekonsiliasi-total?bulan=YYYY-MM&dapur_id=` menyajikan pendapatan, modal invoice, belanja aktual, hutang, selisih per PO, penyebab, dan status yang aman diperbaiki. Default laporan memasukkan invoice paid/unpaid non-draft, mengecualikan cancelled/draft, memakai tanggal invoice untuk invoice dan tanggal nota untuk belanja.
- `POST /api/laporan/rekonsiliasi-total/perbaiki-aman` hanya menyelaraskan status serta sisa hutang pada kelompok yang total transaksi dan pembayaran ledger-nya cocok. Setiap perubahan dicatat di `laporan_keuangan_audit_log`; jumlah hutang dan riwayat pembayaran tidak diubah atau dibuat otomatis.

**Definisi laba rugi**

- `GET /api/laporan/laba-rugi?start_date=&end_date=&include_draft=false` menghitung pendapatan dari `InvoiceDetail.qty × harga_jual` untuk invoice paid dan unpaid yang tidak cancelled. Draft/penawaran dikecualikan secara default; `include_draft=true` memasukkan draft yang statusnya bukan cancelled.
- Modal bahan baku adalah `InvoiceDetail.qty × harga_beli` dari invoice PO bahan baku (atau invoice tanpa PO). `qty_realisasi` tidak menggantikan qty invoice. Invoice PO jenis ops tidak masuk modal bahan baku.
- Perbandingan pembelian menampilkan seluruh nilai beli invoice terhadap `TransaksiBelanja.total` aktual. Estimasi auto-PO yang belum memiliki `receipt_confirmed_at` dikecualikan dari belanja aktual, tetapi disajikan terpisah sebagai estimasi. Nilai selisih per periode memakai tanggal invoice untuk invoice dan tanggal nota untuk belanja; periode lebih dari 31 hari dibucket bulanan, sedangkan rentang pendek dibucket mingguan.
- Biaya operasional adalah `OperasionalCost` berdasarkan tanggal ditambah harga beli invoice PO ops. Overhead konfigurasi dapur (persen laba kotor positif) ditambahkan dalam mode laporan terpisah. Model `OperasionalCost` tidak memiliki dapur, dan tidak ada relasi untuk mendeteksi apabila PO ops yang sama juga dicatat manual sebagai biaya operasional; potensi duplikasi tersebut harus ditinjau manual.
- Rumusnya `laba kotor = pendapatan - modal bahan baku`, `laba bersih = laba kotor - biaya operasional`, dengan margin terhadap pendapatan. Penyebab selisih dalam tabel dapat tumpang tindih; nominal penyebab bukan komponen aditif. UI laporan menampilkan asumsi, waktu data dibuat, dan tautan PO/transaksi yang tersedia.

**Endpoint belanja**

| Method dan path | Fungsi |
|---|---|
| `GET /api/belanja/` | Daftar transaksi dengan filter tanggal, supplier, dapur/PO, status, aktual/estimasi, pencarian, sort, dan pagination server-side. Respons berisi `items`, `total`, `page`, `page_size`, `total_pages`, serta `summary` dari filter yang sama. |
| `GET /api/belanja/{transaksi_id}` | Detail transaksi termasuk baris dan informasi alokasi. |
| `POST /api/belanja/` | Buat transaksi; dapat memecah satu payload ke beberapa transaksi berdasarkan supplier. |
| `PUT /api/belanja/{transaksi_id}` | Ganti detail/alokasi dan hitung ulang total, harga terkait, serta hutang. |
| `DELETE /api/belanja/{transaksi_id}` | Hapus transaksi, turunan hutang/pembayaran, dan sinkronkan PO terdampak. |
| `POST /api/belanja/{transaksi_id}/bayar` | Tandai lunas dan catat pembayaran hutang otomatis bila ada. |
| `GET /api/belanja/summary-harian` | Ringkasan pembelanjaan per hari. |
| `GET /api/belanja/match-po/{item_id}` | Cari baris PO berisi item dan qty tersisa, opsional berdasarkan tanggal/dapur/jenis PO. |
| `GET /api/belanja/match-po-by-name` | Pencarian item melalui nama master maupun nama mentah baris PO. |
| `GET /api/belanja/available-pos` | Daftar PO non-cancelled untuk dipilih saat belanja. |
| `GET /api/belanja/invoice-items` | Ambil item invoice non-draft/non-cancelled dari PO aktif untuk fitur impor item dari invoice. |
| `POST /api/belanja/konsolidasi-hutang` | Konsolidasi hutang supplier. |
| `POST /api/belanja/sync-po-hutang` | Sinkronkan estimasi/receipt PO dan terapkan hanya perbaikan status hutang-belanja yang aman. |
| `GET /api/laporan/rekonsiliasi-total` | Rekonsiliasi invoice, nota aktual, hutang, alokasi PO, dan penyebab untuk satu bulan/dapur. |
| `POST /api/laporan/rekonsiliasi-total/perbaiki-aman` | Terapkan sinkronisasi status/sisa hutang yang aman dan catat audit log. |

`GET /api/belanja/` menerima `tanggal_mulai`, `tanggal_selesai`, `supplier_id`, `dapur_id`, `po_id` atau `po_search`, `status` (`draft`, `sebagian`, `lunas`), `jenis` (`aktual` atau `estimasi`), `search`, `sort_by`, `sort_order`, `page`, dan `page_size` (maksimum 100). Jika tanggal tidak diberikan, endpoint memakai bulan berjalan. Filter supplier pada daftar belanja hanya menampilkan supplier aktif; record supplier yang sudah digabung dinonaktifkan, sehingga pilihan tidak berulang dan transaksi lama menggunakan supplier utama hasil penggabungan. Filter estimasi mencakup transaksi auto-PO yang belum dikonfirmasi; filter aktual mengecualikannya. `summary` mencakup jumlah/nilai transaksi, nilai aktual, nilai estimasi, dan estimasi sisa hutang dari hutang unik yang tertaut pada hasil filter. Bila suatu hutang terkonsolidasi hanya sebagian transaksinya masuk filter, sisa hutang dihitung penuh satu kali.

Endpoint pencarian/match dan CRUD belanja menggunakan dependency admin pada router (yang mencakup role yang diizinkan helper tersebut); batas role tambahan juga dipengaruhi middleware/dependency autentikasi backend.

**Frontend belanja dan keterkaitan kas**

- Halaman `/belanja` menyimpan filter, sort, dan pagination di query URL; pencarian ditunda 350 ms, request lama dibatalkan saat filter berubah, dan detail/alokasi baru dimuat saat baris dibuka. Ringkasan bersumber dari hasil seluruh filter, bukan hanya halaman aktif.
- `/belanja/create` adalah jalur sekunder untuk transaksi gabungan lintas PO. Banner mengarahkan pembelian satu PO ke halaman PO; mode **Pilih PO dulu** mem-prefill baris, supplier, qty tersisa, dan alokasi untuk PO draft. Form gabungan tetap mendukung pencarian PO berdasarkan item/nama dan import item invoice.
- `/belanja/[id]` menampilkan detail/alokasi transaksi dan aksi pembayaran sesuai status/role.
- `/belanja/edit/[id]` memungkinkan koreksi baris dan pembagian qty ke PO.
- `rekonsiliasi_kas.py` tidak berada di router belanja, tetapi menghubungkan transaksi belanja dengan mutasi kas melalui pencocokan bank; relasi ini ikut menjadi proteksi penghapusan PO tertentu.
- Rekonsiliasi menampilkan kandidat transaksi belanja dari rentang 9 hari sebelum pembayaran. Jika tidak ada kandidat transaksi dengan kecocokan kuat, sistem juga menampilkan PO minggu yang sama per supplier dan dapur, beserta rincian item serta estimasi nilai `qty × harga PO`. PO dapat ditautkan sebagai referensi pencocokan; estimasi PO bukan bukti nominal pembayaran aktual, sehingga selisih terhadap transfer perlu diperiksa.

### 3.4.3 Invoice secara rinci

Invoice adalah dokumen tagihan kepada dapur, dapat diturunkan dari PO atau dari realisasi PO. Invoice umum (`Invoice`/`InvoiceDetail`) **berbeda** dengan `InvoiceKendaraan`, yang merupakan modul tagihan kendaraan tersendiri.

**Data dan perhitungan**

- Header invoice menyimpan nomor unik, referensi opsional ke PO dan/atau realisasi, dapur, tanggal invoice, jatuh tempo, subtotal/total, status, path PDF, catatan, flag `is_draft`, pembuat, dan waktu pelunasan.
- Detail menyimpan referensi opsional ke detail PO, urutan, nama/satuan item, qty tagihan, qty referensi PO/realisasi, harga beli, harga jual, dan subtotal.
- Subtotal detail = qty × harga jual; total invoice adalah penjumlahan subtotal dan pada implementasi ini tidak menambahkan pajak.
- `is_draft=true` berarti draft/penawaran harga; ini flag terpisah dari enum status (`unpaid`, `paid`, `cancelled`). Jangan menyamakan “draft invoice” dengan status transaksi belanja `draft`.
- Margin nominal per item = (qty × harga jual) − (qty × harga beli). Persentase margin dihitung terhadap harga beli; jika harga beli nol, nilai persentase dikembalikan nol/tidak tersedia sesuai endpoint.

**Pembuatan invoice dari PO**

`POST /api/invoice/generate/{po_id}`:

1. Membutuhkan role finance/admin/super-admin.
2. Memastikan PO berstatus `approved` atau `delivered`; PO lain ditolak.
3. Menolak pembuatan jika sudah ada invoice non-cancelled untuk PO yang sama.
4. Menjalankan sinkronisasi dari alokasi belanja agar biaya aktual/harga PO yang tersedia digunakan.
5. Membuat nomor `INV/tahun/bulan/urutan`, tanggal jatuh tempo dari payload atau default satu hari setelah tanggal invoice.
6. Membuat satu detail invoice untuk tiap detail PO dengan qty PO, harga beli dan jual PO, lalu menghitung total.
7. Mengubah status PO menjadi `invoiced`, menyimpan invoice, dan menghasilkan PDF.

Invoice dari realisasi dibuat melalui `POST /api/realisasi/{realisasi_id}/generate-invoice` di `routers/realisasi.py`; detail invoice menggunakan data qty realisasi, bukan sekadar qty rencana PO. Invoice yang merujuk realisasi tetap memakai model `Invoice`/`InvoiceDetail`.

**Perubahan, pembayaran, dan penghapusan**

- Header dapat diperbarui lewat `PUT /api/invoice/{invoice_id}` untuk metadata/status yang didukung schema; invoice paid tidak dapat diedit. Perubahan tanggal, jatuh tempo, atau catatan menyebabkan PDF dibuat ulang.
- Item dapat ditambah/ubah/hapus dan diurutkan selama invoice belum paid. Perubahan detail memperbarui total dan meregenerasi PDF. Detail ber-`po_detail_id` dapat turut menyinkronkan harga pada PO dan Master Harga.
- `PUT /api/invoice/{invoice_id}/paid` menandai status `paid` dan mengisi `paid_at`; endpoint ini tidak menerima nominal/metode pembayaran. Pencatatan penerimaan/piutang adalah alur modul piutang yang terpisah.
- Invoice paid tidak dapat dihapus. Invoice yang belum paid dapat dihapus tanpa menghapus PO sumber; file PDF yang terkait juga diupayakan untuk dihapus.
- PO yang statusnya `invoiced` terkait erat dengan invoice, tetapi endpoint delete PO tetap menerapkan perlindungan terhadap record turunan.

**Endpoint invoice**

| Method dan path | Fungsi |
|---|---|
| `GET /api/invoice/` | Daftar berhalaman; filter dapur, status, rentang tanggal, jenis PO, dan nomor. Respons juga berisi ringkasan total, unpaid, nilai beli/jual, dan margin. |
| `GET /api/invoice/{invoice_id}` | Detail invoice; operator/akuntan dibatasi ke dapur akun. |
| `POST /api/invoice/generate/{po_id}` | Buat invoice dari PO approved/delivered dan ubah PO ke invoiced. |
| `POST /api/realisasi/{realisasi_id}/generate-invoice` | Buat invoice dari realisasi yang disetujui (endpoint milik router realisasi). |
| `PUT /api/invoice/{invoice_id}` | Ubah metadata invoice yang diperbolehkan; invoice paid terkunci. |
| `PUT /api/invoice/{invoice_id}/paid` | Tandai invoice lunas. |
| `POST /api/invoice/{invoice_id}/details` | Tambah baris invoice. |
| `PUT /api/invoice/details/{detail_id}` | Ubah item/qty/harga; hitung ulang total dan sinkronkan harga terkait bila ada referensi PO. |
| `DELETE /api/invoice/details/{detail_id}` | Hapus item dan hitung ulang total. |
| `PUT /api/invoice/{invoice_id}/details/reorder` | Ubah urutan detail; daftar ID harus sama persis dengan isi invoice. |
| `GET /api/invoice/{invoice_id}/margin` | Rincian harga beli/jual dan margin per item/total; role finance/admin/super-admin. |
| `GET /api/invoice/{invoice_id}/download` | Generate ulang dan unduh PDF invoice standar. |
| `GET /api/invoice/{invoice_id}/download-with-margin` | PDF internal dengan rincian harga beli/jual/margin; role admin/super-admin. |
| `GET /api/invoice/recap` | Rekap agregat item invoice dalam rentang tanggal/dapur; tidak menyertakan draft/cancelled. |
| `GET /api/invoice/tracking-belanja` | Membandingkan qty/nilai invoice dengan alokasi transaksi belanja dalam rentang tanggal. |
| `DELETE /api/invoice/{invoice_id}` | Hapus invoice non-paid, tetapi tidak menghapus PO sumber. |

PDF standar dihasilkan oleh `services/invoice_generator.py`, mencakup identitas perusahaan/dapur, nomor dan tanggal, status/jatuh tempo, tabel item, subtotal/total, catatan, serta elemen dokumen. Generator juga memiliki varian PDF margin dan invoice kendaraan. Endpoint download menjalankan generate ulang supaya template terbaru diterapkan.

**Frontend invoice**

- `/invoice` menampilkan daftar, status, ringkasan margin, unduhan PDF, serta akses ke tampilan margin sesuai role.
- `/invoice/[id]` menampilkan dan mengedit detail invoice, menghitung ulang ringkasan harga beli/jual/margin, serta menyediakan aksi tandai lunas/hapus sesuai izin.
- `/invoice/rekap` menampilkan rekap item dan tracking transaksi belanja dibanding invoice.
- `invoiceApi` di `frontend/lib/api.js` membungkus operasi list/get/generate/edit/detail/reorder/paid/download/margin/rekap/tracking.

### 3.5 Model data dan schema API

`backend/models.py` berisi ORM SQLAlchemy dan enum status. Entitas utama:

- **Akun dan struktur**: `User`, `Dapur`, `Notification`.
- **Katalog**: `MasterItem`, `MasterHarga`, `DapurItemSupplier`.
- **Pengadaan**: `PurchaseOrder`, `PODetail`, `JadwalPM`, `PORealisasi`, `PORealisasiDetail`.
- **Dokumen**: `Invoice`, `InvoiceDetail`, `InvoiceKendaraan`, `InvoiceKendaraanDetail`, `SuratJalan`, `SuratJalanDetail`, `RAB`, `RABDetail`, `RekapMinggu`, `RekapMingguDetail`.
- **Supplier dan kewajiban**: `Supplier`, `HutangSupplier`, `PembayaranHutang`, `PiutangDapur`, `Reimbursement`.
- **Pembelian dan kas**: `TransaksiBelanja`, `TransaksiBelanjDetail`, `BelanjaPOAlokasi`, `BelanjaPOTambahan`, `MutasiKas`, `MutasiKasTransaksi`, `OperasionalCost`.
- **Analitik dan konfigurasi**: `PriceHistory`, `HetCache`, `KonfigurasiSystem`, `RekapPembelanjaan`, `RekapPembeljanDetail`.

Status dan kategori seperti status PO/invoice, jenis PO, status hutang/piutang, status belanja, kategori operasional, jenis porsi, sumber harga, dan tipe notifikasi didefinisikan sebagai enum di file model tersebut.

`backend/schemas.py` berisi kontrak Pydantic untuk validasi masukan dan serialisasi keluaran: request login/user, dapur, jadwal/pagu, master item/harga, PO/detail/rekomendasi, realisasi, invoice, surat jalan, RAB, supplier, hutang/piutang, operasional, rekap, reimbursement, dashboard, dan pagination. Model schema API terpisah dari ORM agar bentuk request/response dapat dikendalikan.

### 3.6 Service backend

| File service | Fungsi |
|---|---|
| `services/excel_importer.py` | Normalisasi nama item, parsing nilai rupiah/tanggal, pemrosesan blok tanggal, pembersihan outlier IQR, impor histori harga dari Excel, dan pembacaan histori. |
| `services/invoice_generator.py` | Format angka/tanggal serta pembuatan PDF invoice standar, invoice dengan margin, dan invoice kendaraan. |
| `services/marketlist_generator.py` | Penyusunan PDF marketlist dari data PO/pembelian. |
| `services/rekap_pembelanjaan_generator.py` | Pembuatan dokumen PDF rekap pembelanjaan. |
| `services/sj_generator.py` | Pembuatan PDF surat jalan. |
| `services/mutasi_kas.py` | Parsing data mutasi kas dari XLSX/PDF; normalisasi tanggal, waktu, nominal, deskripsi, dan kolom, termasuk penyambungan deskripsi/baris PDF lintas halaman. |
| `services/kepokmas_scraper.py` | Pengambilan harga komoditas/HET, pencocokan fuzzy nama komoditas, dan penggunaan cache HET. |
| `services/price_service.py` | Logika layanan data harga. |
| `services/tren_harga_service.py` | Pengolahan tren dan analitik harga. |
| `services/po_recommender.py` | Logika rekomendasi item/kuantitas PO. |
| `services/po_supplier_debt.py` | Logika terkait hutang supplier yang berhubungan dengan PO. |
| `services/laporan_keuangan.py` | Definisi finansial bersama, filter invoice/estimasi, rekonsiliasi bulanan, dan seleksi perbaikan hutang aman. |
| `services/pdf_extractor.py` | Ekstraksi informasi dari dokumen PDF. |

### 3.7 Script, data, dan test Python

- `clean_db.py`, `fix_db.py`, `fix_empty_roles.py`, `fix_user_roles.py`: utilitas perbaikan/maintenance database; bukan endpoint aplikasi.
- `migrate_*.py`, `scratch_migrate*.py`: script migrasi atau eksperimen migrasi terpisah. Tinjau isi dan target database sebelum menjalankannya.
- `scratch_test*.py`: script pengujian/manual eksperimen, bukan suite test resmi.
- `patch.py` di root: script patch lokal; tinjau source sebelum dipakai.
- `Rekap Mei-Juni 2026.xlsx`: file data/spreadsheet, bukan modul program.
- `tests/`: tes terarah untuk validasi belanja, penghapusan invoice/PO, mutasi kas, rekomendasi PO, histori rekomendasi, dan hutang supplier PO.
- `generated/`: subdirektori hasil dokumen, antara lain `invoices`, `invoices_kendaraan`, `marketlist`, `rekap_pembelanjaan`, dan `surat_jalan`.
- `uploads/`: area file masukan. Jangan menganggap file di direktori upload/generated sebagai source code.

## 4. Frontend (Next.js)

Frontend menggunakan Pages Router. `frontend/pages/` menentukan URL halaman, sedangkan komponen dan helper bersama berada di `components/` dan `lib/`.

### 4.1 Halaman berdasarkan fitur

| Area | Route UI | Kegunaan |
|---|---|---|
| Autentikasi dan utama | `/login`, `/` | Login, dashboard, widget nota supplier tertunda, dan badge pengingat. |
| Master/struktur | `/dapur`, `/master-item`, `/master-harga`, `/users`, `/pengaturan` | Dapur, katalog item/harga, user, dan konfigurasi. |
| Pengadaan | `/jadwal-pm`, `/jadwal-pm/weekly`, `/po`, `/po/create`, `/po/import`, `/po/[id]`, `/realisasi`, `/realisasi/create`, `/realisasi/[id]` | Jadwal/pagu, PO dengan panel pagu live dan stepper status, konfirmasi nota bertahap, keputusan qty kurang, propagasi harga, impor PO, dan realisasi. |
| Pembelian | `/belanja`, `/belanja/create`, `/belanja/[id]`, `/belanja/edit/[id]`, `/rekap-pembelanjaan` | Transaksi belanja gabungan lintas PO; mode PO draft mengisi item/alokasi otomatis. Nota untuk satu PO approved dikelola di detail PO. |
| Dokumen | `/invoice`, `/invoice/[id]`, `/invoice/rekap`, `/invoice-kendaraan`, `/surat-jalan`, `/surat-jalan/[id]`, `/rekap` | Invoice, kendaraan, surat jalan, dan rekap mingguan. |
| Keuangan | `/hutang`, `/piutang`, `/operasional`, `/overhead`, `/pembayaran-supplier`, `/reimbursement`, `/rekonsiliasi-kas`, `/arus-kas` | Hutang-piutang, operasional, reimbursement, arus kas, rekonsiliasi. |
| Laporan dan analitik | `/laporan`, `/laporan/laba-rugi`, `/laporan/margin`, `/laporan/rab-mingguan`, `/analitik-dapur`, `/harga-analitik`, `/harga-forecast` | Laporan keuangan, analitik dapur, tren dan forecast harga. |
| Supplier | `/supplier` | Administrasi supplier. |

Selain halaman aplikasi, terdapat route contoh bawaan `/api/hello` dan beberapa halaman/aset bawaan Next.js. Route contoh tersebut bukan API bisnis FastAPI.

### Catatan migrasi dan backup produksi

Perubahan penerimaan supplier, qty kurang, dan audit harga menggunakan migrasi aditif yang dijalankan melalui `init_db()`; kolom/tabel lama tidak dihapus. Sebelum deployment produksi, buat dan verifikasi backup database serta file invoice, uji pemulihan backup, lalu jalankan migrasi pada staging terlebih dahulu. Migrasi produksi dilakukan saat maintenance window dengan log dan ruang disk yang cukup. Jangan menghapus tabel histori/alokasi lama sebagai bagian dari pembaruan ini.

### 4.2 Komponen dan library bersama

- `components/Layout.jsx`: layout aplikasi, guard sederhana berbasis keberadaan token, header, responsivitas sidebar, notifikasi, serta helper tampilan seperti Rupiah, tanggal, badge status, dan modal konfirmasi.
- `components/Sidebar.jsx`: navigasi fitur, menu yang disaring berdasarkan role pengguna, panduan visual alur Jadwal PM → PO → Nota → Invoice, badge nota tertunda, identitas pengguna, dan logout.
- `components/NotificationBell.jsx`: antarmuka notifikasi.
- `components/SupplierPicker.jsx`: pemilih supplier yang dapat digunakan ulang.
- `components/WeekRangePicker.jsx`: pemilih rentang minggu.
- `lib/api.js`: instance Axios; membaca `NEXT_PUBLIC_API_URL`, menambahkan token Bearer, menormalkan pesan error API, dan menghapus token serta mengarahkan ke login pada respons 401. File ini juga mengekspor helper API per domain.
- `lib/useCurrentUser.js`: akses data pengguna yang sedang login.
- `lib/weekRange.js`: helper perhitungan rentang minggu.
- `pages/_app.js`, `pages/_document.js`: bootstrap aplikasi Next.js dan struktur dokumen HTML.
- `styles/globals.css`, `styles/Home.module.css`: style global dan style halaman.

Nilai default URL API frontend adalah `http://localhost:8000/api`; build deployment dapat mengisi `NEXT_PUBLIC_API_URL`. Di konfigurasi Docker, variabel tersebut diberikan pada build frontend.

### 4.3 Dependensi frontend

Dependensi runtime utama: Next.js, React, Axios, `date-fns`, dan Recharts. Script yang tersedia: `npm run dev`, `npm run build`, `npm start`, dan `npm run lint`.

## 5. Backend Go

`backend-go/` mendokumentasikan backend untuk migrasi bertahap dari FastAPI, menggunakan database MySQL yang sama tanpa migrasi schema otomatis.

- `main.go`: membaca konfigurasi, membuka database, membangun handler, memasang CORS, dan memulai HTTP server.
- `config.go`: konfigurasi dari environment (`DB_*`, `HTTP_PORT`, `SECRET_KEY`, `ACCESS_TOKEN_EXPIRE_HOURS`, `CORS_ORIGIN`).
- `database.go`: koneksi `database/sql`, pool koneksi, ping awal, dan adaptor GORM.
- `auth.go`: login bcrypt, penerbitan/verifikasi JWT, middleware autentikasi, lookup user, dan profil.
- `handlers/po_handler.go`: endpoint baca PO dengan pagination dan preload detail.
- `models/po.go`: model Go untuk `purchase_order` dan `po_detail`, beserta enum status dan jenis PO.
- `README.md`: instruksi menjalankan layanan dan kompatibilitas JWT/password.

Endpoint yang terdaftar dalam versi saat ini:

- `GET /health` dan `GET /api/health`
- `POST /api/auth/login`
- `GET /api/auth/me` (JWT)
- `GET /api/po` (JWT; pagination `page` dan `limit`)

Port default Go adalah `8080`. Karena jalur ini masih terbatas, gunakan FastAPI untuk fitur bisnis yang belum dipindahkan.

## 6. Gateway WhatsApp

`wa-bot/index.js` membangun Express API pada port `3001`:

- Membuat klien `whatsapp-web.js` dengan autentikasi lokal.
- Menampilkan QR di log untuk memasangkan akun WhatsApp.
- Menyimpan status siap/tidak siap dari event klien.
- `POST /api/send`: menerima `number` dan `message`, menormalisasi nomor Indonesia berawalan `0` ke `62`, lalu mengirim pesan.
- `GET /api/status`: melaporkan apakah klien siap.
- Menangani event kegagalan autentikasi dan disconnect.

`wa-bot/Dockerfile` memasang Chromium untuk Puppeteer. `package.json` menyatakan dependensi Express, CORS, QR terminal, dan `whatsapp-web.js`. Gateway ini bukan backend transaksi dan tidak memiliki akses database pada implementasi yang terlihat.

## 7. Deployment dan jaringan

`docker-compose.yml` mendefinisikan layanan:

| Layanan | Port host | Keterangan |
|---|---:|---|
| `db` | internal Docker | MySQL 8, volume persisten `mysql_data`, health check. |
| `backend` | `127.0.0.1:8000` | FastAPI, menunggu health check database, volume upload/generated. |
| `frontend` | `127.0.0.1:3000` | Next.js production build. |
| `wabot` | `127.0.0.1:3001` | Gateway WhatsApp. |

Semua layanan berada dalam network Docker `kgrsn-network`. Volume persisten didefinisikan untuk database, upload backend, dan dokumen generated.

Dockerfile:

- `backend/Dockerfile`: Python 3.10, install `requirements.txt`, jalankan Uvicorn dengan worker dan proxy-header support.
- `frontend/Dockerfile`: build multi-stage Next.js standalone dan start server di port 3000.
- `wa-bot/Dockerfile`: Node 18 Alpine plus Chromium, start `index.js`.
- `backend-go/Dockerfile`: build Go statis dan start binary di port 8080.

`nginx.conf.example` memetakan domain frontend ke `127.0.0.1:3000` dan domain API ke `127.0.0.1:8000`; contoh API memperbesar batas body dan timeout untuk operasi impor/ekspor serta PDF.

### Keamanan deployment

- Jangan memakai password database, JWT secret, atau akun bootstrap default untuk publik.
- Ganti kredensial contoh di `docker-compose.yml` dan pindahkan rahasia deployment ke environment/secret manager yang aman.
- Batasi akses langsung ke port internal, pastikan TLS aktif pada reverse proxy, dan verifikasi CORS sesuai origin resmi.
- Lindungi endpoint backup/import serta file upload dan generated dengan otorisasi dan kebijakan akses yang sesuai.
- Backend Go harus menggunakan `SECRET_KEY` yang kompatibel dengan FastAPI bila kedua backend perlu memvalidasi token yang sama.
- Jangan menaruh file `.env`, kredensial, data produksi, atau hasil dump database ke repository.

## 8. Alur proses bisnis inti

### Pengadaan sampai invoice

1. Master item, master harga, dapur, jadwal PM, dan pagu disiapkan.
2. PO dibuat manual, diimpor, atau dibantu rekomendasi; berisi detail item, kuantitas, harga, dapur, tanggal, dan jenis PO.
3. PO dapat diperiksa terhadap jadwal/pagu lalu disetujui.
4. Realisasi mencatat barang aktual dan dapat melalui proses submit/approval.
5. Surat jalan dan invoice dapat dibuat dari PO atau realisasi; dokumen PDF disimpan di direktori generated.

### Pembelian dan hutang

1. Transaksi belanja dicatat dengan item, supplier, tanggal, dan bukti bila relevan.
2. Item dapat dicocokkan terhadap PO dan dialokasikan; transaksi dapat memperbarui status pembelian PO/invoice melalui helper sinkronisasi.
3. Nota supplier memakai satuan yang sama dengan PO; qty dan harga aktual dicatat langsung tanpa konversi. Jika satuan pada nota berbeda, koreksi satuan/qty PO terlebih dahulu sebelum mencatat penerimaan.
4. Pembayaran belanja dan konsolidasi hutang mencatat penyelesaian kewajiban supplier.
5. Status hutang-belanja tidak diubah saat startup; perbaikan eksplisit hanya dilakukan jika nilai BLJ dan ledger pembayaran konsisten serta dicatat di audit log.

### Kas dan pelaporan

1. Mutasi kas/bank diimpor dari spreadsheet atau PDF.
2. Parser PDF mempertahankan konteks transaksi yang terpotong di akhir halaman dan menyambungkannya dengan halaman berikutnya; PDF hasil scan berbasis gambar tetap memerlukan OCR sebelum diimpor.
3. Halaman rekonsiliasi menampilkan ringkasan mutasi per minggu, kandidat transaksi, serta PO yang disaring per minggu dan supplier bila transaksi aktual belum cocok.
4. Persetujuan PO pada rekonsiliasi mengonfirmasi transaksi estimasi PO yang sudah ada, mencatat qty/harga aktual sesuai alokasi PO, lalu mencatat pembayaran sebesar mutasi. Kekurangan pembayaran tetap menjadi hutang; transfer yang melebihi hutang PO terpilih ditolak.
5. Setelah receipt dan pembayaran PO dikonfirmasi, tautan rekonsiliasi tidak dapat dibatalkan dari halaman ini karena itu tidak akan membatalkan receipt maupun pembayaran.
6. Data transaksi, pembayaran, hutang/piutang, operasional dan PO menjadi sumber laporan keuangan, arus kas, margin, dan analitik dapur.

### Panduan operasional rekonsiliasi mutasi

Prinsip pencocokan adalah **periksa transaksi belanja (BLJ) aktual terlebih dahulu; gunakan PO hanya jika tidak ada BLJ aktual yang relevan**. Mutasi kredit ditampilkan sebagai arus kas masuk dan tidak dicocokkan dengan pembelian.

#### 1. Pilih periode dan baca ringkasan

- Periode halaman menggunakan minggu **Minggu–Sabtu**. Ringkasan menampilkan kas keluar/masuk, BLJ/PO yang dicocokkan, mutasi non-pembelian, debit yang perlu tindak lanjut, dan jumlah/nilai BLJ dengan sisa belum dibayar.
- Panel **BLJ dengan sisa belum dibayar** memeriksa transaksi aktual pada jendela tanggal terkait. Nilai sisa memakai alokasi mutasi serta hutang supplier bila tersedia; transaksi dengan riwayat alokasi lama yang ambigu harus diperiksa manual.
- Daftar mutasi dapat difilter menjadi semua mutasi, arus kas masuk, perlu tindak lanjut, non-pembelian, debit dengan kandidat relevan, debit tanpa kandidat relevan, atau mutasi yang sudah cocok.
- Filter **Belum dicocokkan (ada kandidat)** dan **Tidak ada kandidat relevan** didasarkan pada sinyal kandidat sistem; keduanya bukan keputusan bahwa suatu transfer pasti benar atau salah.

#### 2. Periksa kandidat BLJ terlebih dahulu

- Sistem menampilkan transaksi belanja dalam rentang **9 hari sebelum tanggal pembayaran**, dan tanggal belanja harus lebih awal daripada tanggal mutasi. Transaksi estimasi PO yang belum dikonfirmasi tidak diperlakukan sebagai BLJ aktual di daftar kandidat ini.
- Urutan kandidat mempertimbangkan nomor transaksi/PO dalam deskripsi, kemiripan nama supplier, item, lokasi PO, nominal, dan jarak tanggal. Kandidat tetap perlu diperiksa secara manual; daftar yang muncul bukan jaminan kecocokan.
- Periksa supplier, tanggal, nomor BLJ/PO, item, lokasi dapur, dan nominal. Label **Nominal pas** hanya berarti jumlah mutasi sama dengan jumlah transaksi yang dipilih, bukan bukti bahwa supplier atau pembeliannya benar.
- Pencarian pada daftar kandidat dapat digunakan untuk mencari nomor transaksi atau supplier. Jika satu transfer membayar beberapa BLJ, pilih lebih dari satu transaksi; halaman menampilkan total pilihan dan selisih terhadap mutasi. Sistem juga mendukung satu transaksi yang dibayar melalui beberapa transfer.
- Sistem dapat menyarankan hingga tiga kombinasi kandidat relevan dengan sisa nominal yang tepat. Kombinasi ini hanya alat bantu pencarian terbatas, bukan pencocokan otomatis; periksa supplier, nota, dan item sebelum menggunakannya.
- Pencocokan manual memvalidasi rentang tanggal dan sisa pembayaran, tetapi tidak mensyaratkan total transaksi sama dengan nominal mutasi. Setiap selisih perlu dikonfirmasi; selisih lebih dari Rp10.000 wajib disertai catatan. Untuk transfer gabungan, isi alokasi nominal per BLJ.

#### 3. Gunakan PO jika BLJ aktual belum tersedia

- **PO minggu ini per supplier** ditampilkan jika tidak ada kandidat transaksi aktual yang cukup relevan dan terdapat PO yang memenuhi syarat pada minggu mutasi. Sistem menampilkan supplier, nomor/tanggal PO, dapur, item, estimasi, dan selisih nominal. Daftar ini adalah referensi untuk ditinjau, bukan rekomendasi yang otomatis benar.
- PO yang dapat dipilih harus berada pada minggu yang sama dengan mutasi dan berstatus approved, delivered, atau invoiced. Satu persetujuan mutasi hanya boleh berisi PO dari **satu supplier**, tetapi dapat berisi beberapa PO dari supplier tersebut.
- Tombol **Setujui & buat transaksi aktual** menggunakan transaksi estimasi PO yang masih pending, mengonfirmasi penerimaan berdasarkan alokasi qty/harga PO, mencatat pembayaran dari tanggal dan nominal mutasi, lalu menautkan transaksi/PO ke mutasi. Alur ini bukan pengganti pemeriksaan nota dan tidak membuat transaksi aktual dari nominal mutasi tanpa estimasi PO.
- Pembayaran sebagian diperbolehkan dan sisa hutang tetap terbuka. Nominal mutasi harus positif dan tidak boleh lebih besar daripada total sisa hutang PO yang dipilih.
- Jika muncul pesan bahwa transaksi estimasi PO tidak tersedia atau sudah dikonfirmasi, periksa PO dan transaksi BLJ-nya terlebih dahulu. Estimasi mungkin sudah dikonfirmasi atau tidak lagi berstatus pending; jangan mengulang persetujuan tanpa memeriksa transaksi yang ada.

#### 4. Impor, pencocokan otomatis, dan penanganan kasus tanpa kandidat

- Impor menerima `.xlsx` dan `.pdf` hingga 20 MB. Excel dibaca dari semua sheet. PDF berbasis teks dibaca dari semua halaman dan baris/deskripsi yang terpotong di akhir halaman dapat disambungkan ke halaman berikutnya. PDF hasil scan berbasis gambar belum didukung dan perlu OCR sebelum diimpor.
- Fingerprint mutasi menggunakan tanggal, waktu, nominal, arah debit/kredit, dan saldo akhir; deskripsi tidak menentukan identitas mutasi. Baris dengan identitas sama dan deskripsi pecahan digabung, sedangkan impor ulang melewati baris yang sudah tersimpan dan dapat memperkaya deskripsi yang lebih lengkap.
- Hasil impor merangkum jumlah baris terbaca/digabung, mutasi baru, baris yang sudah pernah diimpor, serta total debit/kredit. Sistem memeriksa kontinuitas saldo antarmutasi dan membandingkan total dengan ringkasan rekening koran bila tersedia; peringatan menampilkan lokasi sheet/halaman untuk ditinjau.
- Setelah impor, sistem mencoba pencocokan otomatis untuk debit yang belum cocok: nominal harus sama persis, supplier harus dapat dikenali dari deskripsi, relasinya tidak ambigu, dan tanggal BLJ harus berada dalam jendela 9 hari. Tombol **Cocokkan otomatis** menjalankan aturan yang sama.
- Untuk meninjau kemungkinan duplikat yang telanjur tersimpan, jalankan `python reconcile_mutasi_duplicates.py` dari direktori `backend`. Perintah ini **dry-run** dan tidak mengubah data. Periksa laporan dan backup database terlebih dahulu; gunakan `python reconcile_mutasi_duplicates.py --apply` hanya setelah setuju. Mode apply menandai duplikat lewat `duplicate_of_id`, tidak menghapus baris, memilih baris yang sudah cocok bila hanya ada satu, dan menahan grup dengan beberapa kecocokan untuk pemeriksaan manual.
- Migrasi startup `migrate_mutasi_kas_duplicate_tracking` menambah kolom pelacakan duplikat. Rollback tersedia lewat `rollback_mutasi_kas_duplicate_tracking`; rollback menghapus penanda duplikat, sehingga lakukan hanya setelah backup dan setelah memahami bahwa baris yang ditandai akan kembali ikut perhitungan.
- Alias penerima yang dipelajari dari pencocokan menjadi saran setelah satu pilihan dan baru dipercaya untuk pencocokan otomatis setelah dua pilihan. Alias manual dapat langsung dipercaya; admin keuangan dapat mengunci, melepas kunci, atau menghapus alias melalui **Kelola alias penerima supplier**.
- Jika transfer bukan pembelian, klasifikasikan sebagai non-pembelian dan isi alasan. Klasifikasi dapat dilakukan satuan atau massal, mengeluarkan mutasi dari daftar tindak lanjut, dan dapat dikembalikan. Aturan kata kunci hanya memberi saran; sistem tidak mengklasifikasikan mutasi otomatis.
- Setiap pencocokan manual/otomatis, pembatalan pencocokan, dan klasifikasi dicatat di **Riwayat audit** beserta pelaku, sumber tindakan, nilai, dan rincian terkait. Gunakan riwayat ini untuk menelusuri perubahan.
- Migrasi klasifikasi menambah kolom `non_pembelian_*` serta indeks; rollback tersedia lewat `rollback_mutasi_kas_classification`. Tabel aturan dan audit dihapus melalui `rollback_mutasi_kas_audit`, sedangkan alias lewat `rollback_mutasi_kas_supplier_alias`. Lakukan rollback saat aplikasi dihentikan, setelah backup, dan bersamaan dengan rollback versi kode yang memakai tabel/kolom tersebut.
- Jika tidak ada BLJ maupun PO yang sesuai, buat/catat PO terlebih dahulu bila pembelian memang direncanakan, lalu buka detail PO dan gunakan **Catat nota aktual** pada tabel pemeriksaan agar transaksi aktual terbentuk. Setelah itu kembali ke rekonsiliasi. Jangan membuat kecocokan hanya karena nominalnya sama.
- Keterangan mutasi seperti `bb-ayam-tgs-28`, `ops-gas-b2-4`, atau `bb-telurtambahan-bangodua-5` dapat membantu menelusuri kategori, dapur, atau tanggal, tetapi format keterangan bergantung pada sumber rekening dan bukan aturan yang selalu dapat dikenali otomatis.

#### 5. Pembatalan dan batasan

- Pencocokan BLJ biasa dapat dibatalkan dari halaman rekonsiliasi. Setelah receipt PO dan pembayaran dikonfirmasi, pencocokan tidak dapat dibatalkan dari halaman ini karena tindakan tersebut tidak membatalkan penerimaan maupun pembayaran.
- Kandidat dengan nominal jauh berbeda, supplier tidak jelas, atau satu mutasi yang mungkin merupakan gabungan banyak pembelian harus ditinjau manual bersama data nota/PO sebelum disimpan.

### Harga

Riwayat harga dapat diimpor dari Excel; layanan analitik mengolah histori, melakukan pencocokan item, menyajikan dashboard/forecast, dan menyediakan HET melalui scraper/cache yang tersedia.

## 9. Pengujian dan pemeriksaan

Tes backend yang tersedia berada di `backend/tests/` dan berfokus pada validasi pembelian, mutasi kas, penghapusan PO/invoice, rekomendasi PO, histori rekomendasi, serta hutang supplier.

Jalankan tes Python dari direktori backend menggunakan interpreter/environment proyek, misalnya:

```powershell
cd backend
python -m pytest tests
```

Periksa frontend dari direktori `frontend`:

```powershell
npm run lint
npm run build
```

Untuk memeriksa kontrak API yang sedang berjalan, gunakan FastAPI `/docs`. Backend Go menyediakan `go.mod`; periksa paket yang diperlukan lalu jalankan `go test ./...` dari `backend-go` bila test Go ditambahkan/tersedia.

## 10. Catatan pemeliharaan

- Perbarui dokumentasi endpoint ketika router atau schema API berubah.
- Perubahan database perlu kompatibel dengan data yang sudah ada; tinjau migrasi dan lakukan backup sebelum perubahan produksi.
- Pastikan field ORM, schema Pydantic, payload frontend, dan model Go yang memetakan tabel tetap konsisten.
- Jangan menjalankan script `fix_*`, `clean_db.py`, `migrate_*.py`, atau `scratch_*` pada database produksi tanpa meninjau isi, target koneksi, dan efeknya.
- Direktori `backend/venv`, `frontend/node_modules`, `frontend/.next`, dan file hasil generate adalah dependency/build/output lokal, bukan source yang perlu didokumentasikan satu per satu.

## 11. Rekonsiliasi transfer dan laporan multi-dapur

- `GET /api/rekonsiliasi-kas/transfers-without-note?bulan=YYYY-MM` memakai definisi bersama di `services/laporan_keuangan.py`: debit yang tidak diklasifikasikan non-pembelian, bukan duplikat, dan belum tertaut ke nota BLJ aktual. Estimasi PO belum dikonfirmasi tidak dianggap nota aktual.
- Membuat nota dari transfer yang belum tertaut memakai tanggal nota yang dapat dikoreksi, supplier terdaftar, alokasi penuh qty ke PO, pembayaran hutang, tautan mutasi, dan audit dalam satu proses transaksi. Selisih nominal transfer dan nota tetap ditampilkan untuk review; tidak dibuat pembayaran melebihi sisa hutang.
- Periode hanya ditandai “pernah dilaporkan” secara eksplisit; penanda audit ini tidak mengunci data dan harus diperiksa bila ada nota yang diinput terlambat. Peringatan keterlambatan UI menggunakan ambang 7 hari.
- Laporan laba rugi, margin, dan ringkasan tahunan menerima `dapur_ids`, `group_by=dapur|gabungan|kustom`, dan `custom_groups` berupa JSON kelompok bernama yang memuat `dapur_ids`. Kelompok kustom harus mencakup setiap dapur terpilih tepat satu kali.
- `OperasionalCost` tidak mempunyai `dapur_id`; laporan kelompok tidak membagi biaya ini secara asumtif. Biaya ditampilkan sebagai biaya bersama dan dikurangkan satu kali pada total konsolidasi. PO operasional tetap dihitung pada biaya operasional, bukan modal bahan baku.
- `GET /api/dashboard/financial-summary` memakai service laporan yang sama untuk KPI dan tren. Nilai hutang berjalan berarti sisa hutang supplier saat ini; nota tertunda berarti estimasi PO yang belum dikonfirmasi.
- Belum ada migrasi skema untuk dukungan fitur ini; penandaan periode disimpan pada tabel audit yang telah tersedia. Tes unit menghitung nilai dari database uji SQLite; tidak ada perubahan data produksi.

## 12. Ringkasan Belanja Mingguan

- Endpoint `GET /api/belanja/ringkasan-mingguan` membandingkan BLJ aktual menurut tanggal nota dengan nilai pembelian invoice (`qty × harga_beli`) dalam rentang Minggu–Sabtu.
- Pengelompokan utama memakai `item_id` master dan satuan dasar. Jika `item_id` tidak tersedia, dipakai nama yang dinormalisasi dengan format lowercase, pemotongan tanggal pada nama, penghapusan kata `tambahan`, pembersihan tanda baca, dan penyatuan spasi.
- Pasangan dengan selisih berlawanan tanda dan nominal yang sama ditandai `nama_satuan_beda` bila nama/satuan berbeda. Pasangan tersebut ditampilkan sebagai satu grup dengan netto nol bila jumlah baris seimbang.
- Penyebab `belanja_belum_masuk`, `tidak_ada_di_invoice`, `nama_satuan_beda`, `harga_beda`, `qty_beda`, dan `pembulatan` dihitung backend. Ambang pembulatan default adalah Rp1.000.
- Nilai selisih dibulatkan ke integer rupiah. Positif berarti BLJ aktual lebih besar dari modal invoice.
- Status tindak lanjut disimpan aditif pada tabel `selisih_belanja_review`. Alias permanen yang dibuat lewat **Anggap sama** disimpan aditif pada `aliases_selisih_belanja`; tindakan ini hanya lewat konfirmasi eksplisit admin/finance.
- Halaman mendukung filter dapur banyak, pencarian debounce, penyebab, status review, ambang selisih, sorting, ekspor CSV, URL query, dan drawer sumber koreksi. Tidak ada perubahan data lewat tampilan ringkasan kecuali status review atau alias yang disimpan lewat aksi.

## 13. Konsistensi nilai dashboard, invoice, dan transaksi belanja

- Dashboard laporan dan halaman laporan default memakai periode bulan berjalan agar cocok dengan default halaman Invoice dan Transaksi Belanja.
- Pendapatan dashboard/invoice dihitung dari `InvoiceDetail.qty × InvoiceDetail.harga_jual`, termasuk invoice paid dan unpaid, tanpa draft/cancelled.
- Nilai Belanja Aktual pada halaman transaksi dan dashboard dihitung hanya dari transaksi aktual: estimasi PO dengan `receipt_confirmed_at` kosong dikecualikan.
- Untuk gabungan semua dapur, nilai belanja aktual memakai total header transaksi aktual agar sama dengan ringkasan halaman Transaksi Belanja.
- Untuk satu atau beberapa dapur, nilai dialokasikan menurut detail alokasi PO/estimasi PO pada dapur tersebut agar tidak dibebankan dua kali.
