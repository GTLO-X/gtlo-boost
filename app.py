import os, io, glob, base64, sqlite3, random, subprocess, requests, urllib.parse
from datetime import datetime
from flask import Flask, request, redirect, url_for, render_template_string, session, send_from_directory, jsonify

try:
    import qrcode
except Exception:
    qrcode = None

try:
    from PIL import Image, ImageOps
except Exception:
    Image = None

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "gtlo-smm-secret-2026")
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "smm.db")
UPLOAD_DIR = os.path.join(BASE_DIR, "uploads")
os.makedirs(UPLOAD_DIR, exist_ok=True)

def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def decode_qris_file(filepath: str) -> str:
    if not filepath or not os.path.exists(filepath):
        return ""
    candidates = [filepath]
    temp_files = []
    if Image is not None:
        try:
            im = Image.open(filepath).convert("L")
            im_contrast = ImageOps.autocontrast(im)
            t1 = filepath + "_gray.png"
            im_contrast.save(t1)
            candidates.append(t1)
            temp_files.append(t1)

            w, h = im_contrast.size
            if h > w:
                top = int((h - w) * 0.45)
                im_crop = im_contrast.crop((0, top, w, min(h, top + w)))
                t2 = filepath + "_crop.png"
                im_crop.save(t2)
                candidates.append(t2)
                temp_files.append(t2)
        except Exception:
            pass

    found = ""
    for path in candidates:
        try:
            p = subprocess.run(["zbarimg", "--raw", "-q", path], capture_output=True, text=True, timeout=8)
            for line in p.stdout.splitlines():
                txt = line.strip()
                if txt.startswith("000201"):
                    found = txt
                    break
        except Exception:
            pass
        if found:
            break

    for tf in temp_files:
        try:
            os.remove(tf)
        except Exception:
            pass
    return found

def init_db():
    db = get_db()
    db.executescript("""
    CREATE TABLE IF NOT EXISTS settings (
        id INTEGER PRIMARY KEY,
        store_name TEXT,
        wa_admin TEXT,
        payment_info TEXT,
        api_url TEXT,
        api_id TEXT,
        api_key TEXT,
        markup_pct REAL,
        admin_pin TEXT,
        qris_img TEXT DEFAULT '',
        qris_raw TEXT DEFAULT ''
    );
    CREATE TABLE IF NOT EXISTS services (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        provider_id TEXT,
        category TEXT,
        name TEXT,
        price_modal REAL,
        price_sell REAL,
        min_qty INTEGER,
        max_qty INTEGER
    );
    CREATE TABLE IF NOT EXISTS orders (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        order_code TEXT UNIQUE,
        service_id INTEGER,
        service_name TEXT,
        target TEXT,
        qty INTEGER,
        price_modal REAL,
        price_sell REAL,
        status TEXT,
        provider_order_id TEXT,
        created_at TEXT
    );
    """)
    for col in ("qris_img", "qris_raw"):
        try:
            db.execute(f"ALTER TABLE settings ADD COLUMN {col} TEXT DEFAULT ''")
        except Exception:
            pass
    cur = db.execute("SELECT COUNT(*) FROM settings").fetchone()[0]
    if cur == 0:
        db.execute("""
        INSERT INTO settings (id, store_name, wa_admin, payment_info, api_url, api_id, api_key, markup_pct, admin_pin, qris_img, qris_raw)
        VALUES (1, 'GTLO BOOST', '6281234567890', 'Scan QRIS di atas untuk membayar sesuai nominal tagihan.', '', '', '', 50, '1234', '', '')
        """)
    cfg = db.execute("SELECT * FROM settings WHERE id=1").fetchone()
    if not cfg["qris_raw"]:
        existing = glob.glob(os.path.join(UPLOAD_DIR, "qris_store.*"))
        for fpath in existing:
            if fpath.endswith(("_gray.png", "_crop.png")):
                continue
            decoded = decode_qris_file(fpath)
            if decoded:
                db.execute("UPDATE settings SET qris_raw=? WHERE id=1", (decoded,))
                print(">>> QRIS berhasil terbaca otomatis! Nominal dinamis AKTIF.")
                break

    srv_count = db.execute("SELECT COUNT(*) FROM services").fetchone()[0]
    if srv_count == 0:
        demo = [
            ("101", "Instagram", "Instagram Followers Indonesia [Refill 30 Hari]", 25000, 32500, 100, 10000),
            ("102", "Instagram", "Instagram Likes Real Cepat", 4000, 6000, 50, 20000),
            ("201", "TikTok", "TikTok Followers Permanen [High Quality]", 30000, 45000, 100, 10000),
            ("202", "TikTok", "TikTok Views FYP Instan", 800, 1200, 500, 100000),
        ]
        db.executemany("""
        INSERT INTO services (provider_id, category, name, price_modal, price_sell, min_qty, max_qty)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """, demo)
    db.commit()
    db.close()

def crc16_ccitt(data: bytes) -> str:
    crc = 0xFFFF
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
    return f"{crc:04X}"

def make_dynamic_qris(raw_qris: str, amount: int) -> str:
    q = (raw_qris or "").strip()
    if not q.startswith("000201") or len(q) < 20 or amount <= 0:
        return ""
    if len(q) >= 8 and q[-8:-4] == "6304":
        q = q[:-8]
    if q.startswith("000201010211"):
        q = "000201010212" + q[12:]
    amt_str = str(int(amount))
    tag54 = f"54{len(amt_str):02d}{amt_str}"
    if "5802ID" in q:
        q = q.replace("5802ID", f"{tag54}5802ID", 1)
    else:
        q += tag54
    payload = q + "6304"
    return payload + crc16_ccitt(payload.encode("utf-8"))

def render_qr_base64(payload: str) -> str:
    if not payload or qrcode is None:
        return ""
    try:
        qr = qrcode.QRCode(box_size=8, border=2)
        qr.add_data(payload)
        qr.make(fit=True)
        img = qr.make_image(fill_color="black", back_color="white")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:
        return ""

def call_provider(cfg, payload):
    if not cfg["api_url"] or not cfg["api_key"]:
        return {"status": False, "msg": "API Pusat belum diisi di menu Admin."}
    data = dict(payload)
    if cfg["api_id"]:
        data["api_id"] = cfg["api_id"]
        data["api_key"] = cfg["api_key"]
    else:
        data["key"] = cfg["api_key"]
    try:
        r = requests.post(cfg["api_url"], data=data, timeout=15)
        return r.json()
    except Exception as e:
        return {"status": False, "msg": f"Gagal terhubung ke server pusat: {e}"}

def sync_order_status(db, cfg, ord_row):
    if ord_row and ord_row["provider_order_id"] and cfg["api_url"]:
        res = call_provider(cfg, {"action": "status", "order": ord_row["provider_order_id"], "id": ord_row["provider_order_id"]})
        st = res.get("status") or (res.get("data") or {}).get("status")
        if st and isinstance(st, str) and st != ord_row["status"]:
            db.execute("UPDATE orders SET status=? WHERE id=?", (st, ord_row["id"]))
            db.commit()
            return db.execute("SELECT * FROM orders WHERE id=?", (ord_row["id"],)).fetchone()
    return ord_row

BASE_HTML = r"""
<!doctype html>
<html lang="id">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{ cfg['store_name'] }}</title>
<style>
  *{box-sizing:border-box;font-family:system-ui,-apple-system,sans-serif}
  body{margin:0;background:#0b0f19;color:#e2e8f0;padding-bottom:40px}
  .nav{background:#111827;border-bottom:1px solid #1f2937;padding:14px 16px;display:flex;justify-content:space-between;align-items:center;position:sticky;top:0;z-index:10}
  .brand{font-weight:800;font-size:17px;color:#38bdf8;letter-spacing:.5px}
  .nav a{color:#94a3b8;text-decoration:none;font-size:13px;margin-left:12px;font-weight:600}
  .wrap{max-width:540px;margin:18px auto;padding:0 14px}
  .card{background:#111827;border:1px solid #1f2937;border-radius:12px;padding:16px;margin-bottom:16px}
  h2{margin:0 0 12px;font-size:16px;color:#f8fafc}
  label{display:block;font-size:12px;color:#94a3b8;margin:10px 0 5px;font-weight:600}
  input,select,textarea{width:100%;padding:11px;border-radius:8px;border:1px solid #334155;background:#0f172a;color:#fff;font-size:14px}
  .btn{display:inline-block;width:100%;padding:12px;border:none;border-radius:8px;background:#0284c7;color:#fff;font-weight:700;font-size:14px;cursor:pointer;text-align:center;text-decoration:none;margin-top:14px}
  .btn-green{background:#16a34a}
  .btn-sm{padding:7px 11px;font-size:12px;width:auto;margin-top:4px}
  .price-box{background:#0f172a;border:1px dashed #38bdf8;border-radius:8px;padding:12px;margin-top:12px;display:flex;justify-content:space-between;align-items:center}
  .price-val{font-size:18px;font-weight:800;color:#38bdf8}
  .badge{padding:3px 8px;border-radius:6px;font-size:11px;font-weight:700;background:#1e293b;color:#38bdf8}
  .alert{background:#1e293b;border-left:4px solid #38bdf8;padding:10px 12px;border-radius:6px;font-size:13px;margin-bottom:14px}
  .row-item{border-bottom:1px solid #1f2937;padding:10px 0;font-size:13px}
  .row-item:last-child{border-bottom:none}
</style>
</head>
<body>
<div class="nav">
  <div class="brand">{{ cfg['store_name'] }}</div>
  <div>
    <a href="{{ url_for('index') }}">Order</a>
    <a href="{{ url_for('cek_status') }}">Cek Pesanan</a>
    <a href="{{ url_for('admin') }}">Admin</a>
  </div>
</div>
<div class="wrap">
  {% if msg %}<div class="alert">{{ msg }}</div>{% endif %}
  {{ content|safe }}
</div>
</body>
</html>
"""

@app.route("/uploads/<filename>")
def uploaded_file(filename):
    return send_from_directory(UPLOAD_DIR, filename)

@app.route("/", methods=["GET", "POST"])
def index():
    db = get_db()
    cfg = db.execute("SELECT * FROM settings WHERE id=1").fetchone()
    services = db.execute("SELECT * FROM services ORDER BY category, price_sell").fetchall()

    if request.method == "POST":
        srv_id = int(request.form.get("service_id", 0))
        target = request.form.get("target", "").strip()
        qty = int(request.form.get("qty", 0))
        srv = db.execute("SELECT * FROM services WHERE id=?", (srv_id,)).fetchone()
        if not srv or not target or qty < srv["min_qty"] or qty > srv["max_qty"]:
            return redirect(url_for("index", msg="Data pesanan tidak valid atau jumlah di luar batas min/max."))

        total_sell = round((srv["price_sell"] / 1000.0) * qty)
        total_modal = round((srv["price_modal"] / 1000.0) * qty)
        code = f"ORD-{random.randint(10000, 99999)}"
        now = datetime.now().strftime("%Y-%m-%d %H:%M")

        db.execute("""
        INSERT INTO orders (order_code, service_id, service_name, target, qty, price_modal, price_sell, status, provider_order_id, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, 'Menunggu Bayar', '', ?)
        """, (code, srv["id"], srv["name"], target, qty, total_modal, total_sell, now))
        db.commit()
        return redirect(url_for("invoice", code=code))

    body = render_template_string(r"""
    <div class="card">
      <h2>Buat Pesanan Baru</h2>
      <form method="POST">
        <label>Pilih Layanan</label>
        <select name="service_id" id="srv" onchange="hitung()" required>
          {% for s in services %}
          <option value="{{ s['id'] }}" data-price="{{ s['price_sell'] }}" data-min="{{ s['min_qty'] }}" data-max="{{ s['max_qty'] }}">
            [{{ s['category'] }}] {{ s['name'] }} — Rp{{ "{:,.0f}".format(s['price_sell']).replace(',', '.') }}/1K
          </option>
          {% endfor %}
        </select>
        <div id="info_limit" style="font-size:11px;color:#94a3b8;margin-top:4px"></div>

        <label>Username / Link Target (Pastikan Akun Tidak Privat)</label>
        <input type="text" name="target" placeholder="Contoh: @username atau https://..." required>

        <label>Jumlah Pesan</label>
        <input type="number" name="qty" id="qty" value="100" oninput="hitung()" required>

        <div class="price-box">
          <span style="font-size:13px;color:#cbd5e1">Total Bayar:</span>
          <span class="price-val" id="tot_rp">Rp0</span>
        </div>

        <button type="submit" class="btn">Pesan Sekarang</button>
      </form>
    </div>
    <script>
      function hitung(){
        const sel = document.getElementById('srv');
        const opt = sel.options[sel.selectedIndex];
        const harga1k = parseFloat(opt.getAttribute('data-price') || 0);
        const minQ = opt.getAttribute('data-min');
        const maxQ = opt.getAttribute('data-max');
        document.getElementById('info_limit').innerText = `Minimal: ${minQ} | Maksimal: ${maxQ}`;
        const q = parseFloat(document.getElementById('qty').value || 0);
        const tot = Math.round((harga1k / 1000) * q);
        document.getElementById('tot_rp').innerText = 'Rp' + tot.toLocaleString('id-ID');
      }
      hitung();
    </script>
    """, services=services)
    return render_template_string(BASE_HTML, cfg=cfg, content=body, msg=request.args.get("msg"))

@app.route("/invoice/<code>")
def invoice(code):
    db = get_db()
    cfg = db.execute("SELECT * FROM settings WHERE id=1").fetchone()
    ord_row = db.execute("SELECT * FROM orders WHERE order_code=?", (code,)).fetchone()
    if not ord_row:
        return redirect(url_for("index", msg="Kode pesanan tidak ditemukan."))

    qr_src = ""
    is_dynamic = False
    if cfg["qris_raw"]:
        dyn_payload = make_dynamic_qris(cfg["qris_raw"], int(ord_row["price_sell"]))
        qr_src = render_qr_base64(dyn_payload)
        if qr_src:
            is_dynamic = True
    if not qr_src and cfg["qris_img"]:
        qr_src = cfg["qris_img"]

    wa_text = (
        f"Halo Admin {cfg['store_name']}, saya sudah bayar via QRIS:\n"
        f"• Kode Order: {ord_row['order_code']}\n"
        f"• Layanan: {ord_row['service_name']}\n"
        f"• Target: {ord_row['target']}\n"
        f"• Jumlah: {ord_row['qty']}\n"
        f"• Total: Rp{int(ord_row['price_sell']):,}".replace(",", ".")
    )
    wa_link = f"https://wa.me/{cfg['wa_admin']}?text={urllib.parse.quote(wa_text)}"

    body = render_template_string(r"""
    <div class="card">
      <h2>Tagihan Pesanan #{{ o['order_code'] }}</h2>
      <div class="row-item"><b>Status:</b> <span class="badge">{{ o['status'] }}</span></div>
      <div class="row-item"><b>Layanan:</b> {{ o['service_name'] }}</div>
      <div class="row-item"><b>Target:</b> {{ o['target'] }}</div>
      <div class="row-item"><b>Jumlah:</b> {{ o['qty'] }}</div>
      <div class="row-item"><b>Total Bayar:</b> <span style="color:#38bdf8;font-weight:800;font-size:16px">Rp{{ "{:,.0f}".format(o['price_sell']).replace(',', '.') }}</span></div>

      {% if qr_src %}
      <div style="background:#ffffff;padding:14px;border-radius:12px;text-align:center;margin-top:14px">
        <div style="color:#0f172a;font-weight:800;font-size:13px;margin-bottom:4px">SCAN QRIS UNTUK MEMBAYAR</div>
        {% if is_dynamic %}
        <div style="color:#16a34a;font-weight:700;font-size:12px;margin-bottom:8px">✓ Nominal Rp{{ "{:,.0f}".format(o['price_sell']).replace(',', '.') }} otomatis terisi saat di-scan</div>
        {% endif %}
        <img src="{{ qr_src }}" alt="QRIS Pembayaran" style="max-width:230px;width:100%;border-radius:8px;display:block;margin:0 auto">
        <a href="{{ qr_src }}" download="QRIS-{{ o['order_code'] }}.png" style="display:inline-block;margin-top:10px;padding:7px 14px;background:#0f172a;color:#fff;border-radius:6px;font-size:12px;font-weight:700;text-decoration:none">Simpan Gambar QRIS</a>
      </div>
      {% endif %}

      <div class="alert" style="margin-top:12px">
        <b>Info Pembayaran:</b><br>{{ cfg['payment_info'] }}
      </div>
      <a href="{{ wa_link }}" target="_blank" class="btn btn-green">Kirim Bukti Transfer via WhatsApp</a>
      <a href="{{ url_for('cek_status') }}" class="btn" style="background:#334155">Lihat Semua Riwayat Pesanan</a>
    </div>
    <script>
      try {
        const code = "{{ o['order_code'] }}";
        let hist = JSON.parse(localStorage.getItem('gtlo_orders') || '[]');
        hist = [code, ...hist.filter(c => c !== code)].slice(0, 20);
        localStorage.setItem('gtlo_orders', JSON.stringify(hist));
      } catch(e) {}
    </script>
    """, o=ord_row, cfg=cfg, wa_link=wa_link, qr_src=qr_src, is_dynamic=is_dynamic)
    return render_template_string(BASE_HTML, cfg=cfg, content=body, msg=None)

@app.route("/api/history")
def api_history():
    db = get_db()
    cfg = db.execute("SELECT * FROM settings WHERE id=1").fetchone()
    raw = request.args.get("codes", "")
    codes = [c.strip().upper() for c in raw.split(",") if c.strip()][:20]
    items = []
    for c in codes:
        row = db.execute("SELECT * FROM orders WHERE order_code=?", (c,)).fetchone()
        if row:
            row = sync_order_status(db, cfg, row)
            items.append({
                "order_code": row["order_code"],
                "service_name": row["service_name"],
                "target": row["target"],
                "qty": row["qty"],
                "price_sell": int(row["price_sell"]),
                "status": row["status"],
                "created_at": row["created_at"]
            })
    return jsonify(items)

@app.route("/status")
def cek_status():
    db = get_db()
    cfg = db.execute("SELECT * FROM settings WHERE id=1").fetchone()
    q = request.args.get("code", "").strip()
    results = []
    if q:
        q_up = q.upper()
        if q_up.startswith("ORD-"):
            row = db.execute("SELECT * FROM orders WHERE order_code=?", (q_up,)).fetchone()
            if row:
                results.append(sync_order_status(db, cfg, row))
        else:
            rows = db.execute("SELECT * FROM orders WHERE LOWER(target) LIKE ? ORDER BY id DESC LIMIT 20", (f"%{q.lower()}%",)).fetchall()
            for r in rows:
                results.append(sync_order_status(db, cfg, r))

    body = render_template_string(r"""
    <div class="card">
      <h2>Lacak & Riwayat Pesanan</h2>
      <form method="GET">
        <label>Cari Pakai Kode Order atau @Username Target</label>
        <input type="text" name="code" value="{{ q }}" placeholder="Contoh: ORD-12345 atau @username" required>
        <button type="submit" class="btn">Cari Pesanan</button>
      </form>
      {% if q and not results %}
        <div class="alert" style="margin-top:14px">Pesanan untuk <b>{{ q }}</b> tidak ditemukan.</div>
      {% elif results %}
        <div style="margin-top:14px;border-top:1px solid #1f2937;padding-top:10px">
          <div style="font-size:12px;color:#94a3b8;margin-bottom:6px">Hasil Pencarian ({{ results|length }}):</div>
          {% for o in results %}
          <div class="row-item">
            <div style="display:flex;justify-content:space-between;align-items:center">
              <b>{{ o['order_code'] }}</b>
              <span class="badge">{{ o['status'] }}</span>
            </div>
            <div style="margin-top:4px">{{ o['service_name'] }} ({{ o['qty'] }})</div>
            <div style="color:#94a3b8;font-size:12px">Target: {{ o['target'] }} • Rp{{ "{:,.0f}".format(o['price_sell']).replace(',', '.') }}</div>
            <a href="{{ url_for('invoice', code=o['order_code']) }}" style="color:#38bdf8;font-size:12px;text-decoration:none;font-weight:600">Buka Tagihan / QRIS →</a>
          </div>
          {% endfor %}
        </div>
      {% endif %}
    </div>

    <div class="card" id="local_hist_card" style="display:none">
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">
        <h2 style="margin:0">Riwayat Order di HP Ini</h2>
        <a href="javascript:void(0)" onclick="hapusRiwayat()" style="color:#f87171;font-size:11px;text-decoration:none">Bersihkan</a>
      </div>
      <div id="local_hist_list" style="font-size:13px;color:#94a3b8">Memuat riwayat...</div>
    </div>

    <script>
      async function muatRiwayatLokal(){
        let hist = [];
        try { hist = JSON.parse(localStorage.getItem('gtlo_orders') || '[]'); } catch(e) {}
        if(!hist.length) return;
        document.getElementById('local_hist_card').style.display = 'block';
        try {
          const res = await fetch('/api/history?codes=' + encodeURIComponent(hist.join(',')));
          const data = await res.json();
          const box = document.getElementById('local_hist_list');
          if(!data.length){
            box.innerHTML = 'Belum ada data transaksi tersimpan.';
            return;
          }
          box.innerHTML = data.map(o => `
            <div class="row-item">
              <div style="display:flex;justify-content:space-between;align-items:center">
                <b style="color:#f8fafc">${o.order_code}</b>
                <span class="badge">${o.status}</span>
              </div>
              <div style="color:#e2e8f0;margin-top:4px">${o.service_name} (${o.qty})</div>
              <div style="font-size:12px;color:#94a3b8">Target: ${o.target} • Rp${o.price_sell.toLocaleString('id-ID')}</div>
              <a href="/invoice/${o.order_code}" style="color:#38bdf8;font-size:12px;text-decoration:none;font-weight:600">Lihat Tagihan / QRIS →</a>
            </div>
          `).join('');
        } catch(e) {}
      }
      function hapusRiwayat(){
        localStorage.removeItem('gtlo_orders');
        document.getElementById('local_hist_card').style.display = 'none';
      }
      muatRiwayatLokal();
    </script>
    """, q=q, results=results)
    return render_template_string(BASE_HTML, cfg=cfg, content=body, msg=None)

@app.route("/admin", methods=["GET", "POST"])
def admin():
    db = get_db()
    cfg = db.execute("SELECT * FROM settings WHERE id=1").fetchone()

    if request.method == "POST" and request.form.get("act") == "login":
        if request.form.get("pin") == cfg["admin_pin"]:
            session["is_admin"] = True
            return redirect(url_for("admin"))
        return redirect(url_for("admin", msg="PIN Admin salah!"))

    if not session.get("is_admin"):
        body = """
        <div class="card">
          <h2>Login Panel Admin</h2>
          <form method="POST">
            <input type="hidden" name="act" value="login">
            <label>Masukkan PIN Admin</label>
            <input type="password" name="pin" required>
            <button type="submit" class="btn">Masuk</button>
          </form>
        </div>
        """
        return render_template_string(BASE_HTML, cfg=cfg, content=body, msg=request.args.get("msg"))

    msg = request.args.get("msg")
    if request.method == "POST":
        act = request.form.get("act")
        if act == "save_cfg":
            qris_path = cfg["qris_img"] or ""
            qris_raw = cfg["qris_raw"] or ""
            f = request.files.get("qris_file")
            if f and f.filename:
                ext = os.path.splitext(f.filename)[1].lower()
                if ext not in (".png", ".jpg", ".jpeg", ".webp"):
                    ext = ".png"
                fname = f"qris_store{ext}"
                save_to = os.path.join(UPLOAD_DIR, fname)
                f.save(save_to)
                qris_path = f"/uploads/{fname}?v={random.randint(100,999)}"
                qris_raw = decode_qris_file(save_to)
            elif request.form.get("hapus_qris") == "1":
                qris_path = ""
                qris_raw = ""

            db.execute("""
            UPDATE settings SET store_name=?, wa_admin=?, payment_info=?, api_url=?, api_id=?, api_key=?, markup_pct=?, admin_pin=?, qris_img=?, qris_raw=? WHERE id=1
            """, (
                request.form.get("store_name"),
                request.form.get("wa_admin"),
                request.form.get("payment_info"),
                request.form.get("api_url").strip(),
                request.form.get("api_id").strip(),
                request.form.get("api_key").strip(),
                float(request.form.get("markup_pct") or 50),
                request.form.get("admin_pin").strip() or "1234",
                qris_path,
                qris_raw
            ))
            db.commit()
            status_qr = " (QRIS Nominal Otomatis Aktif!)" if qris_raw else " (Gambar QRIS tidak terbaca sebagai QRIS standar)"
            return redirect(url_for("admin", msg=f"Pengaturan disimpan{status_qr}"))

        elif act == "sync_srv":
            res = call_provider(cfg, {"action": "services"})
            raw_list = res.get("data") if isinstance(res.get("data"), list) else (res if isinstance(res, list) else None)
            if not raw_list:
                return redirect(url_for("admin", msg=f"Gagal tarik layanan: {res.get('msg', res)}"))
            db.execute("DELETE FROM services")
            mult = 1.0 + (cfg["markup_pct"] / 100.0)
            for item in raw_list[:150]:
                pid = str(item.get("id") or item.get("service"))
                cat = str(item.get("category", "Umum"))
                nm = str(item.get("name", "Layanan"))
                modal = float(item.get("price") or item.get("rate") or 0)
                jual = round(modal * mult)
                mn = int(item.get("min", 10))
                mx = int(item.get("max", 10000))
                db.execute("INSERT INTO services (provider_id, category, name, price_modal, price_sell, min_qty, max_qty) VALUES (?,?,?,?,?,?,?)",
                           (pid, cat, nm, modal, jual, mn, mx))
            db.commit()
            return redirect(url_for("admin", msg=f"Berhasil sinkron {min(len(raw_list), 150)} layanan dari pusat!"))

        elif act == "process_order":
            oid = int(request.form.get("oid"))
            o = db.execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone()
            srv = db.execute("SELECT * FROM services WHERE id=?", (o["service_id"],)).fetchone()
            if o and srv:
                res = call_provider(cfg, {
                    "action": "add",
                    "service": srv["provider_id"],
                    "link": o["target"],
                    "target": o["target"],
                    "quantity": o["qty"]
                })
                prov_id = str(res.get("order") or (res.get("data") or {}).get("id") or "")
                if prov_id:
                    db.execute("UPDATE orders SET status='Diproses Pusat', provider_order_id=? WHERE id=?", (prov_id, oid))
                    db.commit()
                    return redirect(url_for("admin", msg=f"Order {o['order_code']} terkirim ke pusat! ID Pusat: {prov_id}"))
                else:
                    return redirect(url_for("admin", msg=f"Gagal kirim ke pusat: {res}"))

    saldo_info = "Belum terhubung API"
    if cfg["api_url"] and cfg["api_key"]:
        b_res = call_provider(cfg, {"action": "balance"})
        bal = b_res.get("balance") or (b_res.get("data") or {}).get("balance")
        if bal is not None:
            saldo_info = f"Rp{bal}"

    orders = db.execute("SELECT * FROM orders ORDER BY id DESC LIMIT 20").fetchall()
    body = render_template_string(r"""
    <div class="card">
      <h2>Status Pusat & Sinkron Layanan</h2>
      <div class="row-item"><b>Saldo Deposit Pusat:</b> <span style="color:#4ade80;font-weight:800">{{ saldo_info }}</span></div>
      <form method="POST">
        <input type="hidden" name="act" value="sync_srv">
        <button type="submit" class="btn btn-green">Tarik & Update Daftar Layanan Pusat</button>
      </form>
    </div>

    <div class="card">
      <h2>Daftar Pesanan Masuk</h2>
      {% if not orders %}
        <div style="font-size:13px;color:#94a3b8">Belum ada pesanan masuk.</div>
      {% endif %}
      {% for o in orders %}
      <div class="row-item">
        <b>{{ o['order_code'] }}</b> — <span class="badge">{{ o['status'] }}</span><br>
        {{ o['service_name'] }} ({{ o['qty'] }})<br>
        Target: <code>{{ o['target'] }}</code> | Jual: Rp{{ "{:,.0f}".format(o['price_sell']).replace(',', '.') }}
        {% if o['status'] == 'Menunggu Bayar' %}
        <form method="POST" style="margin-top:6px">
          <input type="hidden" name="act" value="process_order">
          <input type="hidden" name="oid" value="{{ o['id'] }}">
          <button type="submit" class="btn btn-sm btn-green">Terima Bayar & Kirim ke Pusat</button>
        </form>
        {% endif %}
      </div>
      {% endfor %}
    </div>

    <div class="card">
      <h2>Pengaturan Toko, QRIS & API Pusat</h2>
      <form method="POST" enctype="multipart/form-data">
        <input type="hidden" name="act" value="save_cfg">
        <label>Nama Toko</label>
        <input type="text" name="store_name" value="{{ cfg['store_name'] }}">
        <label>Nomor WA Admin (awalan 62)</label>
        <input type="text" name="wa_admin" value="{{ cfg['wa_admin'] }}">

        <label>Upload Gambar QRIS (Otomatis Baca Kode QRIS)</label>
        <input type="file" name="qris_file" id="qris_file" accept="image/*">
        {% if cfg['qris_img'] %}
        <div style="margin-top:8px;background:#0f172a;padding:10px;border-radius:8px;display:flex;align-items:center;gap:12px">
          <img src="{{ cfg['qris_img'] }}" style="width:64px;height:64px;object-fit:cover;border-radius:6px;background:#fff">
          <div style="font-size:12px;color:#94a3b8">
            {% if cfg['qris_raw'] %}
              <span style="color:#4ade80;font-weight:700">✓ Nominal Otomatis Aktif</span><br>
            {% else %}
              <span style="color:#facc15">QRIS Statis (Upload ulang foto QRIS yang jelas)</span><br>
            {% endif %}
            <label style="display:inline;color:#f87171"><input type="checkbox" name="hapus_qris" value="1" style="width:auto"> Hapus QRIS</label>
          </div>
        </div>
        {% endif %}

        <label>Info Pembayaran Tambahan</label>
        <input type="text" name="payment_info" value="{{ cfg['payment_info'] }}">
        <label>Persentase Untung / Markup (%)</label>
        <input type="number" step="1" name="markup_pct" value="{{ cfg['markup_pct']|int }}">
        <label>API URL Pusat (Kosongkan jika masih mode tes)</label>
        <input type="text" name="api_url" value="{{ cfg['api_url'] }}" placeholder="https://contohprovider.com/api">
        <label>API ID Pusat (Isi jika provider minta API ID)</label>
        <input type="text" name="api_id" value="{{ cfg['api_id'] }}">
        <label>API Key Pusat</label>
        <input type="text" name="api_key" value="{{ cfg['api_key'] }}">
        <label>Ganti PIN Admin</label>
        <input type="text" name="admin_pin" value="{{ cfg['admin_pin'] }}">
        <button type="submit" class="btn">Simpan Pengaturan</button>
      </form>
    </div>
    """, cfg=cfg, orders=orders, saldo_info=saldo_info)
    return render_template_string(BASE_HTML, cfg=cfg, content=body, msg=msg)

init_db()
if __name__ == "__main__":
    init_db()
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
