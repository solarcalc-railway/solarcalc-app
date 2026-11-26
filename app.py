"""SolarCalc — Flask, SQLite, Chart.js. Python 3.9+.
Set SOLARCALC_SECRET_KEY as environment variable for persistent sessions.
"""
import os
import json
import math
import sqlite3
import secrets
import re
from datetime import datetime, timedelta
from functools import wraps
from time import time
from werkzeug.security import generate_password_hash, check_password_hash
from flask import Flask, request, render_template_string, redirect, url_for, flash, session, abort, Response, g
from contextlib import contextmanager

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get('SOLARCALC_DB_PATH') or os.path.join(BASE_DIR, 'solarcalc.db')
app = Flask(__name__)
app.config['SECRET_KEY'] = os.environ.get('SOLARCALC_SECRET_KEY') or secrets.token_hex(32)
app.config['MAX_CONTENT_LENGTH'] = 1024 * 1024

# PENGAMAN HOSTING: aktif hanya jika SOLARCALC_PRODUCTION=1.
# Jangan taruh kata sandi/kunci dalam file ini atau berkas ZIP.
PRODUCTION = os.environ.get('SOLARCALC_PRODUCTION') == '1'
ACCESS_USER = 'solarcalc'
ACCESS_PASSWORD = os.environ.get('SOLARCALC_ACCESS_PASSWORD', '')
# Multiuser: akun login sendiri; HTTP Basic demo lama dimatikan HANYA jika flag aktif.
MULTIUSER = os.environ.get('SOLARCALC_MULTIUSER') == '1'
REGISTRATION_CODE = os.environ.get('SOLARCALC_REGISTRATION_CODE', '')
if PRODUCTION:
    persistent_key = os.environ.get('SOLARCALC_SECRET_KEY', '')
    if (len(persistent_key) < 32 or 'GANTI' in persistent_key.upper()
            or (not MULTIUSER and (len(ACCESS_PASSWORD) < 16 or 'GANTI' in ACCESS_PASSWORD.upper()))):
        raise RuntimeError(
            'Hosting SolarCalc memerlukan SOLARCALC_SECRET_KEY (>=32 karakter) '
            'dan untuk demo lama SOLARCALC_ACCESS_PASSWORD (>=16 karakter).'
        )
    app.config.update(
        SECRET_KEY=persistent_key,
        SESSION_COOKIE_SECURE=True,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE='Lax',
        PREFERRED_URL_SCHEME='https',
    )
app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(hours=12)

@app.before_request
def protect_online_demo():
    # Public demo sengaja ditutup; satu password untuk dosen/penguji.
    if not PRODUCTION or MULTIUSER:
        return None
    authorization = request.authorization
    valid = bool(
        authorization
        and (authorization.type or '').lower() == 'basic'
        and secrets.compare_digest((authorization.username or '').encode('utf-8'), ACCESS_USER.encode('utf-8'))
        and secrets.compare_digest((authorization.password or '').encode('utf-8'), ACCESS_PASSWORD.encode('utf-8'))
    )
    if valid:
        return None
    return Response(
        'SolarCalc Demo Privat. Masukkan username dan password yang diberikan pemilik situs.',
        status=401,
        headers={'WWW-Authenticate': 'Basic realm="SolarCalc Demo Privat", charset="UTF-8"'},
        mimetype='text/plain; charset=utf-8',
    )

@app.after_request
def secure_response_headers(response):
    if PRODUCTION:
        response.headers['Cache-Control'] = 'private, no-store'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['X-Frame-Options'] = 'DENY'
        response.headers['Referrer-Policy'] = 'no-referrer'
    return response

DEFAULT_ITEMS = [
    {'device':'Lampu LED','power':10,'quantity':5,'hours':8,'start_hour':18},
    {'device':'Televisi','power':80,'quantity':1,'hours':5,'start_hour':19},
    {'device':'Kipas angin','power':45,'quantity':1,'hours':8,'start_hour':21},
]
DEFAULTS = {
    'sun':'4', 'performance':'0.8', 'panel':'450', 'system_type':'offgrid',
    'battery_voltage':'24', 'autonomy_days':'1', 'dod':'0.8', 'battery_efficiency':'0.9',
    'panel_price':'1500000', 'panel_product':'manual', 'panel_brand_manual':'', 'inverter_price':'3500000', 'battery_price':'2500000',
    'battery_unit_voltage':'12', 'battery_unit_ah':'100', 'controller_price':'1250000',
    'bos_cost':'2000000', 'installation_cost':'1500000', 'tariff':'1444.70',
    'self_consumption':'0.8', 'monthly_fixed_cost':'0', 'annual_maintenance_pct':'1',
    'controller_efficiency':'0.95', 'safety_factor':'1.25',
    'panel_mode':'auto', 'manual_panel_count':'2',
}


# Referensi harga satuan modul PV Indonesia, dicatat 24 November 2026.
# Harga hanya snapshot katalog, BUKAN harga live, bukan rekomendasi desain kelistrikan.
# Pengguna boleh mengubah harga satuan setelah memilih produk.
PANEL_PRICE_REFERENCE_DATE = '24 November 2026'
PANEL_PRICE_REFERENCE_URL = 'https://shop.kiw.co.id/category/pvx-solar-modules-kiw?sort=price_asc'
PANEL_CATALOG = {
    'solana-100': {'brand':'SOLANA', 'model':'PV Module', 'wp':100, 'price':750882},
    'solana-450': {'brand':'SOLANA', 'model':'PV Module', 'wp':450, 'price':3232059},
    'ja-deepblue-550': {'brand':'JA Solar', 'model':'DeepBlue', 'wp':550, 'price':1581250},
    'trina-vertex-575': {'brand':'Trina Solar', 'model':'Vertex', 'wp':575, 'price':1477077},
    'jinko-mono-620': {'brand':'Jinko Solar', 'model':'Monocrystalline', 'wp':620, 'price':1585891},
    'trina-vertex-630': {'brand':'Trina Solar', 'model':'TSM-NE19R', 'wp':630, 'price':1819464},
    'longi-himo-650': {'brand':'LONGi Solar', 'model':'Hi-MO', 'wp':650, 'price':1833215},
    'aiko-650': {'brand':'AIKO Solar', 'model':'Monocrystalline', 'wp':650, 'price':2536162},
}


@contextmanager
def get_db():
    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row
    try:
        with db:
            yield db
    finally:
        db.close()


def init_db():
    with get_db() as db:
        db.execute('''CREATE TABLE IF NOT EXISTS simulations (
          id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL,
          system_type TEXT NOT NULL, total_load REAL NOT NULL,
          total_energy REAL NOT NULL, kwh REAL NOT NULL, sun REAL NOT NULL,
          performance REAL NOT NULL, pv REAL NOT NULL, panel REAL NOT NULL,
          panel_count INTEGER NOT NULL, inverter REAL NOT NULL,
          battery_wh REAL NOT NULL, battery_ah REAL NOT NULL,
          battery_voltage INTEGER NOT NULL, details_json TEXT NOT NULL)''')
        columns = {r['name'] for r in db.execute('PRAGMA table_info(simulations)')}
        if 'extras_json' not in columns:
            db.execute("ALTER TABLE simulations ADD COLUMN extras_json TEXT NOT NULL DEFAULT '{}' ")
        # Migrasi non-destruktif; riwayat lama user_id=NULL TIDAK diberikan
        # otomatis kepada pengunjung/pendaftar pertama.
        if 'user_id' not in columns:
            db.execute('ALTER TABLE simulations ADD COLUMN user_id INTEGER')
        db.execute('''CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL UNIQUE COLLATE NOCASE,
            password_hash TEXT NOT NULL,
            created_at TEXT NOT NULL
        )''')
        db.execute('CREATE INDEX IF NOT EXISTS idx_simulations_owner ON simulations(user_id,id)')
        # Nomor urut privat milik setiap akun; id global tetap digunakan oleh URL.
        if 'user_number' not in columns:
            db.execute('ALTER TABLE simulations ADD COLUMN user_number INTEGER')
        # Migrasi aman simulasi lama yang sudah memiliki pemilik. Nomor berdasarkan ID lama.
        last_by_user = {
            r['user_id']: (r['last_number'] or 0)
            for r in db.execute("""SELECT user_id, MAX(user_number) AS last_number
                                 FROM simulations WHERE user_id IS NOT NULL
                                 GROUP BY user_id""")
        }
        unnumbered = db.execute("""SELECT id, user_id FROM simulations
                                      WHERE user_id IS NOT NULL AND user_number IS NULL
                                      ORDER BY user_id, id""").fetchall()
        for entry in unnumbered:
            user_id = entry['user_id']
            last_by_user[user_id] = last_by_user.get(user_id, 0) + 1
            db.execute('UPDATE simulations SET user_number=? WHERE id=? AND user_id=?',
                       (last_by_user[user_id], entry['id'], user_id))
        db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS idx_simulations_user_number
                                 ON simulations(user_id, user_number)
                                 WHERE user_id IS NOT NULL AND user_number IS NOT NULL""")
        # Catatan nomor terakhir tetap tersimpan walau riwayat dihapus.
        users_columns = {r['name'] for r in db.execute('PRAGMA table_info(users)')}
        if 'last_simulation_number' not in users_columns:
            db.execute('ALTER TABLE users ADD COLUMN last_simulation_number INTEGER NOT NULL DEFAULT 0')
        db.execute("""UPDATE users SET last_simulation_number = MAX(
                          last_simulation_number,
                          COALESCE((SELECT MAX(user_number) FROM simulations
                                    WHERE user_id=users.id),0))""")
        db.execute('''CREATE TABLE IF NOT EXISTS auth_attempts (
            attempt_key TEXT PRIMARY KEY, attempts INTEGER NOT NULL, blocked_until REAL NOT NULL,
            updated_at REAL NOT NULL
        )''')

init_db()

# Perutean dan kepemilikan selalu dicek di server, bukan hanya menyembunyikan tombol.
@app.before_request
def load_signed_in_user():
    g.user = None
    if not MULTIUSER:
        return None
    user_id = session.get('user_id')
    if isinstance(user_id, int):
        with get_db() as db:
            row = db.execute('SELECT id,username FROM users WHERE id=?', (user_id,)).fetchone()
        if row:
            g.user = dict(row)
        else:
            session.clear()
    if request.endpoint not in ('login', 'register', 'static') and g.user is None:
        return redirect(url_for('login'))
    return None

@app.context_processor
def inject_account():
    return {'current_user': getattr(g, 'user', None), 'multiuser': MULTIUSER, 'account_csrf_token': csrf_token, 'csrf_token': csrf_token, 'panel_catalog': PANEL_CATALOG, 'panel_price_reference_date': PANEL_PRICE_REFERENCE_DATE}


def num(v):
    try:
        x = float(v)
        s = f'{x:,.2f}'.rstrip('0').rstrip('.')
        return s.replace(',', '_').replace('.', ',').replace('_', '.')
    except (TypeError, ValueError):
        return str(v)
app.jinja_env.filters['num'] = num

def field_float(form, key, low, high, positive=False):
    raw = form.get(key, DEFAULTS[key])
    try:
        val = float(raw)
    except (ValueError, TypeError):
        raise ValueError(f'Input {key} harus berupa angka.')
    if not math.isfinite(val) or not (low <= val <= high) or (positive and val == 0):
        raise ValueError(f'Input {key} harus berada pada rentang {low}–{high}.')
    return val

def ceil_to(value, step):
    return int(math.ceil(value / step) * step)

def calculate(form):
    sun = field_float(form,'sun',0.1,12)
    performance = field_float(form,'performance',0.01,1)
    panel = int(field_float(form,'panel',1,2000))
    panel_product = str(form.get('panel_product', DEFAULTS['panel_product'])).strip()
    if panel_product != 'manual' and panel_product not in PANEL_CATALOG:
        raise ValueError('Merek/model panel tidak terdaftar. Pilih katalog atau Harga Manual.')
    selected_panel = PANEL_CATALOG.get(panel_product)
    if selected_panel and panel != selected_panel['wp']:
        raise ValueError('Daya panel tidak sesuai model yang dipilih. Silakan pilih ulang merek panel.')
    panel_brand = selected_panel['brand'] if selected_panel else (str(form.get('panel_brand_manual', '')).strip()[:80] or 'Manual / belum ditentukan')
    panel_model = selected_panel['model'] if selected_panel else '—'
    system_type = form.get('system_type','offgrid')
    if system_type not in ('ongrid','offgrid'):
        raise ValueError('Jenis sistem tidak valid.')
    voltage = int(field_float(form,'battery_voltage',12,48))
    if voltage not in (12,24,48):
        raise ValueError('Tegangan sistem baterai harus 12, 24, atau 48 V.')
    autonomy = field_float(form,'autonomy_days',0.5,30)
    dod = field_float(form,'dod',0.1,1)
    efficiency = field_float(form,'battery_efficiency',0.1,1)
    unit_voltage = int(field_float(form,'battery_unit_voltage',1,48))
    unit_ah = field_float(form,'battery_unit_ah',1,2000)
    if voltage % unit_voltage != 0:
        raise ValueError('Tegangan baterai per unit harus dapat disusun seri ke tegangan sistem (misalnya 12 V ke 24 V).')
    panel_price = field_float(form,'panel_price',0,1e12)
    # Simpan perbedaan harga dari snapshot katalog. Ini hanya keterangan;
    # tidak mengubah perhitungan biaya atau hasil simulasi.
    panel_price_changed = bool(
        selected_panel and not math.isclose(
            panel_price, selected_panel['price'], rel_tol=0, abs_tol=0.005
        )
    )
    inverter_price = field_float(form,'inverter_price',0,1e12)
    battery_price = field_float(form,'battery_price',0,1e12)
    controller_price = field_float(form,'controller_price',0,1e12)
    bos_cost = field_float(form,'bos_cost',0,1e12)
    installation_cost = field_float(form,'installation_cost',0,1e12)
    tariff = field_float(form,'tariff',0,1e7)
    self_use = field_float(form,'self_consumption',0,1)
    monthly_fixed = field_float(form,'monthly_fixed_cost',0,1e9)
    maintenance_pct = field_float(form,'annual_maintenance_pct',0,50)
    controller_eff = field_float(form,'controller_efficiency',0.1,1)
    safety_factor = field_float(form,'safety_factor',1,3)

    names = form.getlist('device[]')
    powers = form.getlist('power[]')
    quantities = form.getlist('quantity[]')
    hours = form.getlist('hours[]')
    starts = form.getlist('start_hour[]')
    if not names or len(names) > 100 or not (len(names)==len(powers)==len(quantities)==len(hours)==len(starts)):
        raise ValueError('Masukkan 1–100 peralatan dengan data lengkap.')
    rows=[]; load=0; energy=0
    for i,name in enumerate(names):
        name=(name.strip() or f'Peralatan {i+1}')[:100]
        try:
            power=float(powers[i]); qty=int(quantities[i]); hrs=float(hours[i]); start=float(starts[i])
        except (ValueError, TypeError):
            raise ValueError(f'Data peralatan {i+1} tidak valid.')
        if not all(map(math.isfinite,(power,hrs,start))) or not 0<=power<=100000 or not 1<=qty<=1000 or not 0<=hrs<=24 or not 0<=start<24:
            raise ValueError(f'Daya, jumlah, atau jam untuk {name} tidak valid.')
        l=power*qty; e=l*hrs
        rows.append(dict(device=name,power=power,quantity=qty,hours=hrs,start_hour=start,load=l,energy=e))
        load+=l; energy+=e
    if energy<=0 or load<=0:
        raise ValueError('Beban dan energi harian harus lebih dari nol.')

    pv_needed=math.ceil(energy/(sun*performance))
    recommended_panel_count=math.ceil(pv_needed/panel)
    panel_mode=str(form.get('panel_mode','auto')).strip().lower()
    if panel_mode not in ('auto','manual'):
        raise ValueError('Mode jumlah panel harus Otomatis atau Manual.')
    if panel_mode=='manual':
        manual_raw=str(form.get('manual_panel_count','')).strip()
        if not manual_raw.isascii() or not manual_raw.isdecimal():
            raise ValueError('Jumlah panel manual harus berupa bilangan bulat positif.')
        panel_count=int(manual_raw)
        if not (1 <= panel_count <= 1000):
            raise ValueError('Jumlah panel manual harus antara 1 hingga 1000 unit.')
    else:
        panel_count=recommended_panel_count
    pv_installed=panel_count*panel
    inverter=ceil_to(load*1.25,100)
    production_daily=pv_installed*sun*performance/1000
    demand_daily=energy/1000
    energy_surplus_kwh=production_daily-demand_daily
    energy_margin_pct=100*energy_surplus_kwh/demand_daily
    # Ambang 10% merupakan indikator kehati-hatian, bukan standar desain PLTS.
    if energy_surplus_kwh < -1e-9:
        energy_status='defisit'
    elif energy_margin_pct < 10:
        energy_status='margin_rendah'
    else:
        energy_status='surplus'
    production_monthly=production_daily*30
    demand_monthly=energy/1000*30
    battery_wh=0; battery_ah=0; battery_units=0; controller_current=0; controller_rating=0
    battery_series=0; battery_parallel=0; installed_battery_ah=0; installed_battery_wh=0
    if system_type=='offgrid':
        battery_ah=math.ceil(energy*autonomy/(voltage*dod*efficiency))
        battery_wh=battery_ah*voltage
        series=voltage//unit_voltage
        parallel=math.ceil(battery_ah/unit_ah)
        battery_units=series*parallel
        battery_series=series
        battery_parallel=parallel
        installed_battery_ah=parallel*unit_ah
        installed_battery_wh=installed_battery_ah*voltage
        # Estimasi arus charge controller: daya array / tegangan bank, ditambah margin.
        controller_current=pv_installed/voltage/controller_eff*safety_factor
        controller_rating=ceil_to(controller_current,10)

    cost_panels=panel_count*panel_price
    cost_inverter=inverter_price
    cost_batteries=battery_units*battery_price if system_type=='offgrid' else 0
    cost_controller=controller_price if system_type=='offgrid' else 0
    total_cost=cost_panels+cost_inverter+cost_batteries+cost_controller+bos_cost+installation_cost

    # Hanya energi yang langsung digunakan sendiri diasumsikan mengurangi pembelian dari PLN.
    # Tidak memperhitungkan kredit ekspor, biaya tetap, pajak, dan skema tarif khusus.
    eligible_kwh=min(production_monthly*self_use,demand_monthly) if system_type=='ongrid' else 0
    gross_savings=eligible_kwh*tariff
    annual_maintenance=total_cost*maintenance_pct/100
    net_savings_monthly=gross_savings-annual_maintenance/12 if system_type=='ongrid' else 0
    payback=total_cost/(net_savings_monthly*12) if net_savings_monthly>0 else None

    # Perbandingan menggunakan kebutuhan dan harga yang SAMA untuk dua jenis sistem.
    # PV dan inverter diasumsikan sama; Off-grid menambah baterai dan MPPT.
    comparison_battery_ah=math.ceil(energy*autonomy/(voltage*dod*efficiency))
    comparison_units=(voltage//unit_voltage)*math.ceil(comparison_battery_ah/unit_ah)
    ongrid_cost=cost_panels+inverter_price+bos_cost+installation_cost
    offgrid_cost=ongrid_cost+comparison_units*battery_price+controller_price
    comparison_eligible=min(production_monthly*self_use,demand_monthly)
    comparison_gross=comparison_eligible*tariff
    comparison_net=comparison_gross-ongrid_cost*maintenance_pct/100/12
    comparison_payback=ongrid_cost/(comparison_net*12) if comparison_net>0 else None
    comparison=dict(ongrid_cost=ongrid_cost,offgrid_cost=offgrid_cost,
        difference=offgrid_cost-ongrid_cost,battery_units=comparison_units,
        battery_ah=comparison_battery_ah,ongrid_monthly_gross=round(comparison_gross,2),
        ongrid_monthly_net=round(comparison_net,2),
        ongrid_payback=round(comparison_payback,2) if comparison_payback is not None else None)
    # Rata-rata daya setiap interval [jam, jam+1), termasuk peralatan melewati tengah malam.
    hourly_load=[]
    for hour in range(24):
        total=0.0
        for row in rows:
            start=row['start_hour']; duration=row['hours']
            # Penggunaan dapat melewati pukul 00.00; 24 jam berarti selalu menyala.
            overlap=sum(max(0.0,min(hour+1,start+duration-24*k)-max(hour,start-24*k))
                        for k in (0,1))
            total+=row['load']*overlap
        hourly_load.append(round(total,3))
    # Pemisah ribuan dan desimal bergaya Indonesia untuk teks peringatan/rekomendasi.
    # Didefinisikan lokal supaya pengujian calculate() tidak perlu memuat Flask/DB.
    def fmt_id(value, decimals=2):
        rendered = f'{float(value):,.{decimals}f}'
        if decimals:
            rendered = rendered.rstrip('0').rstrip('.')
        return rendered.replace(',', '_').replace('.', ',').replace('_', '.')

    recommendations=[]
    if panel_mode=='manual':
        recommendations.append(
            f'Mode manual: Anda memilih {panel_count} panel; kebutuhan minimum hasil hitung '
            f'adalah {recommended_panel_count} panel ({fmt_id(pv_needed, 0)} Wp). '
            'Pilihan manual memungkinkan pengujian surplus maupun defisit, bukan rekomendasi instalasi.'
        )
    recommendations += [
        f'Kebutuhan panel minimal {fmt_id(pv_needed, 0)} Wp; konfigurasi simulasi {panel_count} × {fmt_id(panel, 0)} Wp = {fmt_id(pv_installed, 0)} Wp.',
        f'Inverter estimasi minimal {fmt_id(inverter, 0)} W (margin 25% dari beban serentak {fmt_id(load, 0)} W). Periksa lonjakan awal motor dan spesifikasi AC/DC.',
    ]
    if system_type=='offgrid':
        recommendations += [
            f'Bank baterai {voltage} V minimal {fmt_id(battery_ah, 0)} Ah untuk cadangan {fmt_id(autonomy)} hari (DoD {dod:.0%}, efisiensi {efficiency:.0%}).',
            f'Contoh susunan baterai {battery_units} unit {unit_voltage} V / {fmt_id(unit_ah)} Ah; verifikasi kompatibilitas seri-paralel dan BMS.',
            f'Charge controller MPPT: arus keluaran estimasi minimal {fmt_id(controller_current, 1)} A, pilih kelas ≥ {controller_rating} A. Pastikan batas tegangan input PV/Voc dan konfigurasi string sesuai.',
        ]
    else:
        recommendations += [
            'Gunakan inverter grid-tie yang sesuai persyaratan interkoneksi dan proteksi anti-islanding.',
            'Penghematan hanya dihitung dari konsumsi sendiri. Ekspor energi ke PLN tidak diasumsikan mendapat kompensasi.',
        ]
    recommendations.append('Periksa shading, suhu, orientasi panel, ukuran kabel, MCB/SPD, grounding, dan kondisi lokasi sebelum pemasangan.')

    technical_warnings=[]
    if energy_status=='defisit':
        if panel_mode=='manual' and panel_count < recommended_panel_count:
            technical_warnings.append(
                f'JUMLAH PANEL MANUAL KURANG: dipilih {panel_count} unit, '
                f'sedangkan rekomendasi minimum {recommended_panel_count} unit. '
                'Periksa konfigurasi atau pilih mode otomatis.'
            )
        technical_warnings.append(
            f'DEFISIT ENERGI: estimasi produksi kurang {fmt_id(abs(energy_surplus_kwh), 3)} kWh/hari '
            f'({fmt_id(abs(energy_surplus_kwh) * 1000, 0)} Wh/hari) dari kebutuhan. '
            'Tambahkan kapasitas panel atau kurangi beban dan lakukan simulasi ulang.')
    elif energy_status=='margin_rendah':
        technical_warnings.append(
            f'MARGIN PRODUKSI RENDAH: cadangan energi hanya {fmt_id(energy_margin_pct)}% '
            f'({fmt_id(energy_surplus_kwh, 3)} kWh/hari; {fmt_id(energy_surplus_kwh * 1000, 0)} Wh/hari). '
            'Ambang perhatian simulasi: 10%. '
            'Periksa sensitivitas terhadap cuaca, shading, suhu, dan variasi performance ratio.')
    else:
        technical_warnings.append(
            f'Estimasi surplus energi {fmt_id(energy_surplus_kwh, 3)} kWh/hari '
            f'({fmt_id(energy_surplus_kwh * 1000, 0)} Wh/hari; {fmt_id(energy_margin_pct)}% dari kebutuhan); '
            'surplus rata-rata bukan jaminan ketersediaan energi setiap saat.')

    # Deteksi berdasarkan NAMA alat, bukan pengukuran arus aslinya.
    import re  # Lokal agar fungsi calculate tetap bisa diuji secara terpisah.
    motor_pattern=r'\b(?:pompa|pump|kulkas|refrigerator|fridge|freezer|kompresor|compressor|kipas|fan|motor|mesin cuci|washing machine|air conditioner|ac|blender|bor|gerinda)\b'
    motor_devices=[r['device'] for r in rows if re.search(motor_pattern,r['device'].casefold())]
    if motor_devices:
        short_names=', '.join(motor_devices[:5])
        if len(motor_devices)>5:
            short_names+=f' dan {len(motor_devices)-5} alat lainnya'
        technical_warnings.append(
            f'POTENSI BEBAN MOTOR TERDETEKSI ({short_names}). '
            'Arus awal motor dapat melebihi daya operasi; kapasitas surge inverter harus diperiksa pada datasheet.')
    technical_warnings.append(
        'Ukuran inverter merupakan estimasi dari beban terpasang dengan margin 25%. '
        'Periksa kapasitas kontinu, surge, DC/AC, tegangan masukan, dan kesesuaian jenis inverter.')
    if system_type=='offgrid':
        technical_warnings.append(
            f'Bank baterai terpilih secara teoritis: {battery_series} seri × {battery_parallel} paralel '
            f'= {battery_units} unit; kapasitas nominal terpasang {installed_battery_ah:g} Ah '
            f'({fmt_id(installed_battery_wh, 0)} Wh). Minimum hitung {fmt_id(battery_ah, 0)} Ah bukan kapasitas unit yang terpasang. '
            'Periksa BMS, DoD aktual, batas arus pengisian, dan kompatibilitas seri-paralel.')
        technical_warnings.append(
            'Pemilihan MPPT masih perkiraan arus. Periksa Voc saat suhu rendah, Vmp, Isc, '
            'batas input PV/MPPT, serta spesifikasi baterai dan controller.')
    else:
        technical_warnings.append(
            'Perencanaan On-grid membutuhkan pemeriksaan kesesuaian inverter grid-tie, '
            'proteksi anti-islanding, serta persyaratan interkoneksi yang berlaku.')
        technical_warnings.append(
            'Penghematan dihitung menggunakan fraksi konsumsi sendiri yang diasumsikan, '
            'bukan simulasi aliran energi grid per jam atau kredit ekspor.')
    return dict(system_type=system_type,total_load=round(load,2),total_energy=round(energy,2),
      kwh=round(energy/1000,3),sun=sun,performance=performance,pv=pv_needed,panel=panel,
      panel_count=panel_count,panel_total=pv_installed,inverter=inverter,battery_wh=battery_wh,
      panel_mode=panel_mode,recommended_panel_count=recommended_panel_count,
      battery_ah=battery_ah,battery_voltage=voltage,autonomy_days=autonomy,dod=dod,
      battery_efficiency=efficiency,battery_units=battery_units,controller_current=round(controller_current,2),
      controller_rating=controller_rating,production_daily=round(production_daily,3),
      production_monthly=round(production_monthly,2),demand_monthly=round(demand_monthly,2),
      eligible_kwh=round(eligible_kwh,2),gross_savings=round(gross_savings,2),
      net_savings_monthly=round(net_savings_monthly,2),payback=round(payback,2) if payback is not None else None,
      annual_maintenance=round(annual_maintenance,2),cost_panels=cost_panels,cost_inverter=cost_inverter,
      cost_batteries=cost_batteries,cost_controller=cost_controller,bos_cost=bos_cost,
      installation_cost=installation_cost,total_cost=total_cost,recommendations=recommendations,rows=rows,comparison=comparison,hourly_load=hourly_load,
      energy_surplus_kwh=round(energy_surplus_kwh,4),energy_margin_pct=round(energy_margin_pct,2),
      energy_status=energy_status,energy_margin_threshold_pct=10,technical_warnings=technical_warnings,
      motor_devices=motor_devices,battery_series=battery_series,battery_parallel=battery_parallel,
      installed_battery_ah=installed_battery_ah,installed_battery_wh=installed_battery_wh,
      battery_unit_voltage=unit_voltage,battery_unit_ah=unit_ah,
      panel_product=panel_product,panel_brand=panel_brand,panel_model=panel_model,
      panel_price_reference_source=PANEL_PRICE_REFERENCE_URL if selected_panel else '',
      panel_price_reference_date=PANEL_PRICE_REFERENCE_DATE if selected_panel else '',
      panel_catalog_price=selected_panel['price'] if selected_panel else None,
      panel_price_changed=panel_price_changed,
      panel_price=panel_price,inverter_price=inverter_price,battery_price=battery_price,
      controller_price=controller_price,tariff=tariff,self_consumption=self_use,
      monthly_fixed_cost=monthly_fixed,annual_maintenance_pct=maintenance_pct,
      controller_efficiency=controller_eff,safety_factor=safety_factor)

def save_simulation(result):
    owner_id = g.user['id'] if MULTIUSER else None
    with get_db() as db:
        # BEGIN IMMEDIATE menjaga nomor unik jika dua request masuk bersamaan.
        if MULTIUSER:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT last_simulation_number FROM users WHERE id=?',
                             (owner_id,)).fetchone()
            if row is None:
                raise ValueError('Akun pengguna tidak ditemukan.')
            user_number = row['last_simulation_number'] + 1
            db.execute('UPDATE users SET last_simulation_number=? WHERE id=?',
                       (user_number, owner_id))
            result['user_number'] = user_number
        else:
            user_number = None
        cur=db.execute('''INSERT INTO simulations
         (created_at,system_type,total_load,total_energy,kwh,sun,performance,pv,panel,panel_count,
         inverter,battery_wh,battery_ah,battery_voltage,details_json,extras_json,user_id,user_number)
         VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',(
         datetime.now().strftime('%Y-%m-%d %H:%M:%S'),result['system_type'],result['total_load'],
         result['total_energy'],result['kwh'],result['sun'],result['performance'],result['pv'],
         result['panel'],result['panel_count'],result['inverter'],result['battery_wh'],
         result['battery_ah'],result['battery_voltage'],json.dumps(result['rows'],ensure_ascii=False),
         json.dumps({k:v for k,v in result.items() if k!='rows'},ensure_ascii=False),
         owner_id,user_number))
        return cur.lastrowid

CSS='''
*{box-sizing:border-box}body{margin:0;background:#f3f7f9;color:#182e39;font:15px/1.55 system-ui,Arial,sans-serif}
header{background:linear-gradient(115deg,#102f49,#0b7b6c);color:white;padding:28px max(20px,calc((100% - 1160px)/2))}
header h1{margin:0;font-size:30px}header p{margin:4px 0 12px;color:#d7eae9}nav a{color:white;margin-right:16px;text-decoration:none;font-weight:600}
main{max-width:1160px;margin:22px auto;padding:0 16px 45px}.card{background:white;border:1px solid #e2eaf0;border-radius:16px;padding:23px;margin:0 0 20px;box-shadow:0 4px 20px #0c29400a}
h2{font-size:20px;margin:0 0 14px}h3{font-size:16px;margin:12px 0}.grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:13px}.grid.two{grid-template-columns:repeat(2,minmax(0,1fr))}
label{display:block;font-size:13px;font-weight:650;color:#4d6470;margin-bottom:5px}input,select{width:100%;padding:10px;border:1px solid #cddbe1;border-radius:9px;background:white;color:#182e39}
small,.muted{color:#667d88}.help{margin:7px 0 17px;color:#5b7380;font-size:13px}.devices{width:100%;border-collapse:collapse;min-width:690px}th,td{padding:10px;border-bottom:1px solid #e6edf0;text-align:left}th{font-size:12px;color:#506977;background:#f3f8fa}.scroll{overflow-x:auto}
button,.btn{border:0;border-radius:9px;background:#087d70;color:white;padding:11px 16px;font-weight:700;cursor:pointer;text-decoration:none;display:inline-block}button.secondary{background:#e8f1f3;color:#254354}button.danger{background:#b63d42}.actions{display:flex;gap:12px;flex-wrap:wrap;margin-top:16px}
.stats{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px}.stat{padding:15px;border:1px solid #dfe9ee;border-radius:12px;background:#f7fafb}.stat b{display:block;font-size:23px;color:#0c7068}.stat span{font-size:12px;color:#60747e}
.notice{background:#fff5df;color:#704d0b;padding:12px;border-radius:10px;margin:10px 0}.error{background:#ffe8e8;color:#8c2929;padding:12px;border-radius:10px;margin:10px 0}
.energy-box{border:1px solid #d6e4e7;padding:17px;border-radius:12px;background:#f6fafb}.energy-box.ok{border-left:5px solid #087d70}.energy-box.low{border-left:5px solid #be8424}.energy-box.bad{border-left:5px solid #bb4040}.energy-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px}.energy-metric{padding:12px;background:white;border:1px solid #e4ecf0;border-radius:10px}.energy-metric b{display:block;font-size:21px}.energy-metric span{font-size:12px;color:#546b77}.warn-list{padding-left:20px}.warn-list li{margin:9px 0}.report-link{background:#214e75}.caution{font-size:13px;color:#617884}
@media(max-width:650px){.energy-grid{grid-template-columns:1fr}}.charts{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:15px}.chart{border:1px solid #e3edf0;border-radius:12px;padding:12px;min-width:0}.chart canvas{width:100%!important;height:220px!important}
ul{padding-left:22px}li{margin:7px 0}.right{text-align:right}.tag{display:inline-block;padding:3px 10px;background:#e6f3f1;color:#14695f;border-radius:20px;font-size:12px}
footer{text-align:center;color:#6b818b;padding:25px}@media(max-width:800px){.grid,.stats{grid-template-columns:repeat(2,minmax(0,1fr))}.charts{grid-template-columns:1fr}}@media(max-width:480px){.grid,.grid.two,.stats{grid-template-columns:1fr}header{padding:22px 16px}}

/* SolarCalc Mobile Friendly: aturan tambahan; rumus dan database tidak diubah. */
html{scroll-behavior:smooth}
main,section,.card,.grid>div,.stat,.energy-metric{min-width:0}
input,select,button,.btn{font-family:inherit}
button,.btn{touch-action:manipulation}
input:focus-visible,select:focus-visible,button:focus-visible,.btn:focus-visible,a:focus-visible{outline:3px solid #f6b544;outline-offset:2px}
.scroll{max-width:100%;overscroll-behavior-inline:contain;-webkit-overflow-scrolling:touch}
.card,.stat,.energy-metric,.chart{overflow-wrap:anywhere}
[hidden]{display:none!important}
@media(max-width:700px){
 html{-webkit-text-size-adjust:100%}
 body{font-size:15px}
 header{padding:19px 16px 16px}
 header h1{font-size:26px}
 header p{font-size:13px;margin:4px 0 10px}
 nav{display:flex;flex-wrap:wrap;gap:9px}
 nav a{display:inline-flex;align-items:center;justify-content:center;min-height:44px;padding:8px 13px;border:1px solid #ffffff52;border-radius:10px;margin:0;background:#ffffff13}
 main{padding:0 12px 28px;margin:14px auto}
 .card{padding:16px 13px;margin-bottom:14px;border-radius:13px}
 h2{font-size:18px;line-height:1.35}
 h3{font-size:15px;line-height:1.35}
 .grid,.grid.two{grid-template-columns:minmax(0,1fr);gap:12px}
 .stats{grid-template-columns:repeat(2,minmax(0,1fr));gap:9px}
 .stat{padding:12px 10px}
 .stat b{font-size:clamp(17px,4vw,22px);overflow-wrap:anywhere}
 .energy-grid,.charts{grid-template-columns:minmax(0,1fr);gap:11px}
 .energy-metric b{font-size:19px}
 .chart{padding:10px}
 .chart canvas{height:245px!important}
 label{font-size:13px}
 input,select{min-height:44px;min-width:0;font-size:16px;padding:10px 11px}
 button,.btn{min-height:44px;font-size:14px;line-height:1.3}
 .actions{display:grid;grid-template-columns:minmax(0,1fr);gap:10px}
 .actions>button,.actions>.btn{width:100%;display:flex;align-items:center;justify-content:center;text-align:center;white-space:normal}
 .help{font-size:13px}
 /* Form peralatan: dari tabel horizontal menjadi kartu per peralatan. */
 .inputs-scroll,.history-scroll{overflow:visible}
 .device-inputs,.device-inputs tbody,.history-table,.history-table tbody{display:block;width:100%;min-width:0}
 .device-inputs thead,.history-table thead{display:none}
 .device-inputs tbody,.history-table tbody{display:grid;gap:12px}
 .device-inputs tbody tr,.history-table tbody tr{display:block;width:100%;border:1px solid #d8e6eb;border-radius:12px;padding:12px;background:#f9fcfc}
 .device-inputs td,.history-table td{display:grid;grid-template-columns:minmax(90px,36%) minmax(0,1fr);align-items:center;gap:9px;padding:7px 0;border:0;min-width:0;overflow-wrap:anywhere}
 .device-inputs td::before,.history-table td::before{content:attr(data-label);font-size:12px;font-weight:700;color:#45616f;line-height:1.35}
 .device-inputs td input{width:100%;min-width:0}
 .device-inputs td:last-child{display:block;padding-top:10px}
 .device-inputs td:last-child::before{content:none}
 .device-inputs td button{width:100%}
 .history-table td:last-child{display:flex;align-items:center;flex-wrap:wrap;gap:7px}
 .history-table td:last-child::before{content:attr(data-label);width:100%}
 .history-table td:last-child .btn,.history-table td:last-child button{min-height:44px}
 .history-table td:last-child form{display:inline-flex!important}
 .scroll:not(.inputs-scroll):not(.history-scroll){border:1px solid #e4edf0;border-radius:10px}
 footer{padding:18px 12px;font-size:12px}
}
@media(max-width:360px){
 .stats{grid-template-columns:minmax(0,1fr)}
 .device-inputs td,.history-table td{grid-template-columns:minmax(77px,35%) minmax(0,1fr);gap:6px}
}
'''
CSS += '''
.account{display:flex;align-items:center;gap:12px;flex-wrap:wrap;margin-top:10px}
.account form{display:inline;margin:0}.account button{background:#e8f1f3;color:#193e52;padding:7px 12px}
.auth-card{max-width:480px;margin:32px auto}.auth-card input{margin-bottom:14px}
.auth-card button{width:100%;margin-top:6px}.auth-help{text-align:center;margin-top:13px}
'''
BASE_HEAD='''<!doctype html><html lang="id"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>SolarCalc</title><style>'''+CSS+'''</style></head><body>
<header><h1>☀ SolarCalc</h1><p>Simulasi Perencanaan PLTS On-grid dan Off-grid</p>
{% if current_user or not multiuser %}<nav><a href="{{ url_for('index') }}">Kalkulator</a><a href="{{ url_for('history') }}">Riwayat Simulasi</a></nav>{% endif %}
{% if current_user %}<div class="account"><span>Akun: <b>{{ current_user.username }}</b></span>
<form action="{{ url_for('logout') }}" method="post"><input type="hidden" name="csrf_token" value="{{ account_csrf_token() }}"><button type="submit">Keluar</button></form></div>{% endif %}
</header><main>
{% with messages=get_flashed_messages(with_categories=true) %}{% for category,message in messages %}<div class="{{ 'error' if category=='error' else 'notice' }}">{{ message }}</div>{% endfor %}{% endwith %}
'''
HOME_HTML=BASE_HEAD+'''
<section class="card"><h2>1. Konfigurasi Sistem</h2>
<form method="post" id="simForm"><input type="hidden" name="csrf_token" value="{{ csrf_token }}">
<div class="grid">
<div><label>Jenis sistem</label><select name="system_type" id="system_type"><option value="offgrid" {% if val('system_type')=='offgrid' %}selected{% endif %}>Off-grid</option><option value="ongrid" {% if val('system_type')=='ongrid' %}selected{% endif %}>On-grid</option></select></div>
<div><label>Jam matahari efektif (jam/hari)</label><input name="sun" type="number" min="0.1" max="12" step="0.1" value="{{ val('sun') }}" required></div>
<div><label>Performance ratio (0–1)</label><input name="performance" type="number" min="0.01" max="1" step="0.01" value="{{ val('performance') }}" required></div>
<div><label>Daya satu panel (Wp)</label><select name="panel" id="panel_capacity" onchange="panelCapacityChanged()">{% for p in [100,200,300,400,450,500,550,575,600,620,630,650] %}<option value="{{p}}" {% if val('panel')|int==p %}selected{% endif %}>{{p}} Wp</option>{% endfor %}</select></div>
<div><label>Mode jumlah panel</label><select name="panel_mode" id="panel_mode" onchange="updatePanelMode()"><option value="auto" {% if val('panel_mode')=='auto' %}selected{% endif %}>Otomatis (sesuai kebutuhan)</option><option value="manual" {% if val('panel_mode')=='manual' %}selected{% endif %}>Manual (uji surplus/defisit)</option></select></div>
<div id="manualPanelGroup"><label>Jumlah panel manual (unit)</label><input name="manual_panel_count" id="manual_panel_count" type="number" min="1" max="1000" step="1" value="{{val('manual_panel_count')}}"><small>Digunakan hanya jika mode Manual dipilih.</small></div>
</div><p class="help">Mode Otomatis menentukan panel minimum dari kebutuhan energi. Mode Manual menghitung produksi dari jumlah panel yang Anda pilih, sehingga dapat menunjukkan defisit. Kapasitas nyata tetap perlu dicek dengan datasheet dan profil lokasi.</p><h3>Pengaturan baterai (khusus Off-grid)</h3><div class="grid">
<div><label>Hari cadangan baterai</label><input name="autonomy_days" type="number" min="0.5" max="30" step="0.5" value="{{val('autonomy_days')}}"></div>
<div><label>DoD baterai (0–1)</label><input name="dod" type="number" min="0.1" max="1" step="0.05" value="{{val('dod')}}"></div>
<div><label>Efisiensi baterai (0–1)</label><input name="battery_efficiency" type="number" min="0.1" max="1" step="0.05" value="{{val('battery_efficiency')}}"></div>
<div><label>Tegangan bank baterai (V)</label><select name="battery_voltage">{% for p in [12,24,48] %}<option value="{{p}}" {% if val('battery_voltage')|int==p %}selected{% endif %}>{{p}} V</option>{% endfor %}</select></div>
<div><label>Tegangan per unit baterai (V)</label><select name="battery_unit_voltage">{% for p in [12,24,48] %}<option value="{{p}}" {% if val('battery_unit_voltage')|int==p %}selected{% endif %}>{{p}} V</option>{% endfor %}</select></div>
<div><label>Kapasitas per unit baterai (Ah)</label><input name="battery_unit_ah" type="number" min="1" step="1" value="{{val('battery_unit_ah')}}"></div>
<div><label>Efisiensi controller (0–1)</label><input name="controller_efficiency" type="number" min="0.1" max="1" step="0.01" value="{{val('controller_efficiency')}}"></div>
<div><label>Faktor keamanan controller</label><input name="safety_factor" type="number" min="1" max="3" step="0.05" value="{{val('safety_factor')}}"></div>
</div><p class="help">Rumus kapasitas baterai: Ah = (Wh/hari × hari cadangan) / (V × DoD × efisiensi). Harga dan spesifikasi hanya untuk simulasi.</p>
<h2>2. Peralatan Listrik</h2><p class="help">Di HP, setiap peralatan ditampilkan sebagai kartu agar mudah diisi. Gunakan tombol Tambah Peralatan untuk menambah beban.</p><div class="scroll inputs-scroll"><table class="devices device-inputs"><thead><tr><th>Peralatan</th><th>Daya (W)</th><th>Jumlah</th><th>Jam/hari</th><th>Mulai pukul (0–23,99)</th><th></th></tr></thead><tbody id="deviceRows">
{% for item in items %}<tr><td data-label="Peralatan"><input aria-label="Nama peralatan" name="device[]" value="{{item.device}}" maxlength="100" required></td><td data-label="Daya (W)"><input aria-label="Daya peralatan dalam watt" name="power[]" type="number" min="0" max="100000" step="any" value="{{item.power}}" required></td><td data-label="Jumlah"><input aria-label="Jumlah peralatan" name="quantity[]" type="number" min="1" max="1000" value="{{item.quantity}}" required></td><td data-label="Jam/hari"><input aria-label="Durasi pemakaian jam per hari" name="hours[]" type="number" min="0" max="24" step="any" value="{{item.hours}}" required></td><td data-label="Mulai (jam)"><input aria-label="Jam mulai pemakaian" name="start_hour[]" type="number" min="0" max="23.99" step="0.25" value="{{item.start_hour|default(0)}}" required></td><td data-label="Aksi"><button type="button" class="secondary" onclick="removeRow(this)">Hapus peralatan</button></td></tr>{% endfor %}
</tbody></table></div><p class="help">Contoh mulai 18 = pukul 18.00, 18.5 = 18.30. Durasi yang melewati tengah malam akan dilanjutkan ke hari berikutnya. Asumsi alat menyala terus selama durasi tersebut.</p><div class="actions"><button type="button" class="secondary" onclick="addRow()">+ Tambah Peralatan</button></div>
<h2 style="margin-top:25px">3. Estimasi Biaya Komponen (Rp)</h2><p class="help">Pilih merek/model panel yang tersedia di katalog Indonesia. Daya panel dan harga contoh akan terisi otomatis, tetapi <b>harga satuan dapat disesuaikan</b>. Harga adalah referensi katalog {{panel_price_reference_date}}, bukan harga real-time atau penawaran resmi. Harga inverter dan controller merupakan asumsi satu paket.</p>
<div class="grid">
<div><label for="panel_product">Merek dan model panel surya</label>
<select name="panel_product" id="panel_product" onchange="selectPanelProduct()">
<option value="manual" {% if val('panel_product')=='manual' %}selected{% endif %}>Harga manual / merek belum dipilih</option>
{% for key,p in panel_catalog.items() %}<option value="{{key}}" data-wp="{{p.wp}}" data-price="{{p.price}}" {% if val('panel_product')==key %}selected{% endif %}>{{p.brand}} — {{p.model}} {{p.wp}} Wp (Rp {{p.price|num}})</option>{% endfor %}
</select><small>Memilih produk memperbarui daya panel di bagian 1 dan harga di samping.</small></div>
<div id="manualPanelBrandBlock"><label for="panel_brand_manual">Merek panel manual (opsional)</label><input id="panel_brand_manual" name="panel_brand_manual" maxlength="80" value="{{val('panel_brand_manual')}}" placeholder="Contoh: merek dan tipe dari toko lokal"></div>
<div><label for="panel_price">Harga satu panel (Rp / unit)</label><input id="panel_price" name="panel_price" type="number" min="0" step="any" value="{{val('panel_price')}}" required><small id="panel_price_note">Harga dapat diedit sesuai penawaran penjual.</small></div>
<div><label>Harga inverter (total)</label><input name="inverter_price" type="number" min="0" step="any" value="{{val('inverter_price')}}"></div>
<div><label>Harga satu unit baterai</label><input name="battery_price" type="number" min="0" step="any" value="{{val('battery_price')}}"></div>
<div><label>Harga charge controller (total)</label><input name="controller_price" type="number" min="0" step="any" value="{{val('controller_price')}}"></div>
<div><label>Kabel, proteksi, BOS (total)</label><input name="bos_cost" type="number" min="0" step="any" value="{{val('bos_cost')}}"></div>
<div><label>Biaya instalasi (total)</label><input name="installation_cost" type="number" min="0" step="any" value="{{val('installation_cost')}}"></div>
</div><p class="help">Referensi harga: <a href="https://shop.kiw.co.id/category/pvx-solar-modules-kiw?sort=price_asc" target="_blank" rel="noopener noreferrer">KIW Commerce — katalog panel surya Indonesia</a>, diakses 24 November 2026. Harga dapat berubah menurut stok, jumlah pembelian, ongkir dan lokasi. Untuk merek atau Wp lain pilih <b>Harga manual</b>; pastikan harga panel dan Wp sudah sesuai.</p><h2 style="margin-top:25px">4. Asumsi Ekonomi On-grid</h2><div class="grid">
<div><label>Tarif energi PLN (Rp/kWh)</label><input name="tariff" type="number" min="0" step="any" value="{{val('tariff')}}"></div>
<div><label>Fraksi produksi dipakai sendiri (0–1)</label><input name="self_consumption" type="number" min="0" max="1" step="0.05" value="{{val('self_consumption')}}"></div>
<div><label>Biaya tetap PLN bulanan (Rp; info)</label><input name="monthly_fixed_cost" type="number" min="0" step="any" value="{{val('monthly_fixed_cost')}}"></div>
<div><label>Perawatan tahunan (% investasi)</label><input name="annual_maintenance_pct" type="number" min="0" max="50" step="0.1" value="{{val('annual_maintenance_pct')}}"></div>
</div><p class="help">Penghematan = min(produksi bulanan × fraksi konsumsi sendiri, kebutuhan bulanan) × tarif PLN. Biaya tetap tidak dianggap hilang; perawatan dikurangkan dari manfaat bersih. Tidak ada kredit ekspor yang diasumsikan.</p>
<div class="actions"><button type="submit">Hitung & Simpan Simulasi</button></div></form></section>
{% if result %}
<section class="card"><h2>Hasil Simulasi <span class="tag">{{'Off-grid' if result.system_type=='offgrid' else 'On-grid'}}</span></h2><p class="muted">Nomor simulasi #{{display_simulation_number}}</p>
<div class="stats"><div class="stat"><b>{{result.total_load|num}} W</b><span>Total beban terpasang</span></div><div class="stat"><b>{{result.total_energy|num}} Wh</b><span>Konsumsi energi per hari</span></div><div class="stat"><b>{{result.panel_count}} unit</b><span>Panel {{result.panel|num}} Wp</span></div><div class="stat"><b>{{result.inverter|num}} W</b><span>Estimasi inverter</span></div></div>
<div class="grid two" style="margin-top:16px"><div><h3>Energi dan Panel</h3><p>Mode panel: <b>{{'Manual' if result.panel_mode=='manual' else 'Otomatis'}}</b> (rekomendasi minimum <b>{{result.recommended_panel_count}} unit</b>)</p><p>Kebutuhan PV minimal: <b>{{result.pv|num}} Wp</b></p><p>Total panel terpasang: <b>{{result.panel_total|num}} Wp</b></p><p>Produksi estimasi: <b>{{result.production_daily|num}} kWh/hari</b> atau <b>{{result.production_monthly|num}} kWh/bulan</b></p></div>
<div><h3>{% if result.system_type=='offgrid' %}Bank Baterai & Controller{% else %}Ekonomi On-grid{% endif %}</h3>
{% if result.system_type=='offgrid' %}<p>Cadangan: <b>{{result.autonomy_days|num}} hari</b>; DoD {{(result.dod*100)|num}}%; efisiensi {{(result.battery_efficiency*100)|num}}%</p><p>Kebutuhan baterai minimum: <b>{{result.battery_ah|num}} Ah / {{result.battery_wh|num}} Wh</b> pada {{result.battery_voltage}} V</p><p>Kapasitas nominal bank baterai hasil konfigurasi: <b>{{result.installed_battery_ah|num}} Ah / {{result.installed_battery_wh|num}} Wh</b> ({{result.battery_units}} unit)</p><p>Controller MPPT: <b>≥ {{result.controller_rating}} A</b> (arus hitung {{result.controller_current|num}} A)</p>
{% else %}<p>Energi yang diasumsikan menggantikan PLN: <b>{{result.eligible_kwh|num}} kWh/bulan</b></p><p>Penghematan kotor: <b>Rp {{result.gross_savings|num}}/bulan</b></p><p>Penghematan bersih setelah estimasi perawatan: <b>Rp {{result.net_savings_monthly|num}}/bulan</b></p><p>Balik modal sederhana: <b>{{(result.payback|string ~ ' tahun') if result.payback is not none else 'Tidak tercapai pada asumsi ini'}}</b></p>{% endif %}</div></div>
</section>
<section class="card" id="energy-check"><h2>Indikator Kecukupan Energi PLTS</h2>
<div class="energy-box {{'bad' if result.energy_status=='defisit' else ('low' if result.energy_status=='margin_rendah' else 'ok')}}">
<h3>{% if result.energy_status=='defisit' %}Defisit energi terestimasi{% elif result.energy_status=='margin_rendah' %}Surplus dengan margin rendah{% else %}Surplus energi berdasarkan asumsi{% endif %}</h3>
<div class="energy-grid">
<div class="energy-metric"><b>{{result.kwh|num}} kWh</b><span>Kebutuhan harian</span></div>
<div class="energy-metric"><b>{{result.production_daily|num}} kWh</b><span>Produksi PV harian (estimasi)</span></div>
<div class="energy-metric"><b>{{result.energy_surplus_kwh|num}} kWh</b><span>Selisih produksi − kebutuhan</span></div>
</div><p><b>Margin energi: {{result.energy_margin_pct|num}}%</b> dibanding kebutuhan harian.</p>
<p class="caution">Ambang peringatan 10% merupakan parameter kehati-hatian dalam aplikasi, bukan standar teknik atau jaminan listrik tersedia 24 jam. Pada Off-grid, energi tersimpan dan profil waktu produksi-beban tetap harus dievaluasi.</p></div>
</section>
<section class="card"><h2>Rincian Investasi Awal</h2><div class="scroll"><table class="devices"><thead><tr><th>Komponen</th><th class="right">Biaya (Rp)</th></tr></thead><tbody>
<tr><td>Panel surya ({{result.panel_count}} × {{result.panel|num}} Wp)<br><small>{{result.panel_brand}}{% if result.panel_product!='manual' %} — {{result.panel_model}}{% endif %}; Rp {{result.panel_price|num}}/unit</small></td><td class="right">{{result.cost_panels|num}}</td></tr><tr><td>Inverter</td><td class="right">{{result.cost_inverter|num}}</td></tr>
{% if result.system_type=='offgrid' %}<tr><td>Baterai ({{result.battery_units}} unit)</td><td class="right">{{result.cost_batteries|num}}</td></tr><tr><td>Charge controller</td><td class="right">{{result.cost_controller|num}}</td></tr>{% endif %}
<tr><td>Kabel, proteksi, BOS</td><td class="right">{{result.bos_cost|num}}</td></tr><tr><td>Instalasi</td><td class="right">{{result.installation_cost|num}}</td></tr><tr><th>Total investasi</th><th class="right">Rp {{result.total_cost|num}}</th></tr></tbody></table></div>
{% if result.panel_product!='manual' %}
{% if result.panel_price_changed %}<p class="help"><b>Harga disesuaikan pengguna:</b> Rp {{result.panel_price|num}}/unit. Harga referensi katalog Rp {{result.panel_catalog_price|num}}/unit ({{result.panel_price_reference_date}}). <a href="{{result.panel_price_reference_source}}" target="_blank" rel="noopener noreferrer">Sumber referensi produk</a> bukan bukti bahwa harga yang diedit merupakan harga jual resmi.</p>
{% else %}<p class="help"><b>Harga sesuai contoh katalog:</b> Rp {{result.panel_price|num}}/unit (referensi {{result.panel_price_reference_date}}). <a href="{{result.panel_price_reference_source}}" target="_blank" rel="noopener noreferrer">Sumber referensi produk</a>; harga belum diverifikasi ulang sebagai penawaran terkini.</p>{% endif %}
{% else %}<p class="help"><b>Harga manual:</b> Rp {{result.panel_price|num}}/unit diisi pengguna tanpa pilihan produk katalog. Verifikasi harga dan spesifikasi kepada penjual.</p>{% endif %}
<p class="help">Belum memasukkan pajak, penggantian komponen, degradasi modul, bunga, inflasi, atau biaya izin. Off-grid tidak otomatis memiliki estimasi penghematan PLN.</p></section>
<section class="card"><h2>Perbandingan Sistem On-grid dan Off-grid</h2><p class="help">Perbandingan menggunakan data beban, kapasitas PV, harga, dan asumsi yang sama. Biaya On-grid tidak mencakup baterai dan MPPT terpisah; biaya Off-grid mencakup keduanya. Asumsi harga inverter masing-masing sistem sama, tetapi harga sebenarnya bisa berbeda.</p>
<div class="scroll"><table class="devices"><thead><tr><th>Parameter</th><th>On-grid</th><th>Off-grid</th></tr></thead><tbody>
<tr><td>Panel terpasang</td><td>{{result.panel_count}} × {{result.panel}} Wp</td><td>{{result.panel_count}} × {{result.panel}} Wp</td></tr>
<tr><td>Inverter estimasi</td><td>{{result.inverter|num}} W (grid-tie)</td><td>{{result.inverter|num}} W (off-grid)</td></tr>
<tr><td>Bank baterai</td><td>Tidak diperlukan pada konfigurasi dasar</td><td>{{result.comparison.battery_ah|num}} Ah, {{result.comparison.battery_units}} unit</td></tr>
<tr><td>Charge controller terpisah</td><td>Tidak diasumsikan</td><td>MPPT (atau terintegrasi inverter)</td></tr>
<tr><td>Investasi awal</td><td><b>Rp {{result.comparison.ongrid_cost|num}}</b></td><td><b>Rp {{result.comparison.offgrid_cost|num}}</b></td></tr>
<tr><td>Penghematan PLN kotor/bulan (estimasi)</td><td>Rp {{result.comparison.ongrid_monthly_gross|num}}</td><td>Tidak dihitung otomatis</td></tr>
<tr><td>Penghematan bersih/bulan setelah perawatan</td><td>Rp {{result.comparison.ongrid_monthly_net|num}}</td><td>Tidak dihitung otomatis</td></tr>
<tr><td>Balik modal sederhana</td><td>{{(result.comparison.ongrid_payback|string ~ ' tahun') if result.comparison.ongrid_payback is not none else 'Tidak tercapai'}}</td><td>Tidak dihitung tanpa skenario biaya pembanding</td></tr>
</tbody></table></div><p><b>Selisih investasi awal Off-grid terhadap On-grid: Rp {{result.comparison.difference|num}}</b></p><p class="help">Penghematan On-grid hanya mengasumsikan konsumsi sendiri, bukan kredit ekspor. Perbandingan ini belum menghitung penggantian baterai, umur komponen, perizinan, atau perubahan tarif PLN. Untuk Off-grid, manfaat ekonominya perlu dinilai terhadap sumber listrik alternatif.</p></section>
<section class="card"><h2>Peringatan Teknis Otomatis</h2><p class="help">Peringatan berbasis asumsi perhitungan dan nama peralatan, bukan pengujian keselamatan listrik di lokasi.</p>
<ul class="warn-list">{% for warning in result.technical_warnings %}<li>{{warning}}</li>{% endfor %}</ul></section>
<section class="card"><h2>Rekomendasi Teknis Otomatis</h2><ul>{% for advice in result.recommendations %}<li>{{advice}}</li>{% endfor %}</ul>
<div class="actions"><a class="btn report-link" href="{{url_for('simulation_report',record_id=simulation_id)}}" target="_blank" rel="noopener">Lihat Laporan • Cetak / Simpan PDF</a></div></section>
<section class="card"><h2>Grafik Simulasi</h2><div class="charts"><div class="chart"><h3>Kebutuhan energi per peralatan (Wh/hari)</h3><canvas id="usageChart"></canvas></div><div class="chart"><h3>Energi harian vs produksi PV (kWh)</h3><canvas id="compareChart"></canvas></div></div><div class="charts" style="margin-top:15px"><div class="chart"><h3>Profil beban harian berdasarkan jam (W rata-rata)</h3><canvas id="hourlyChart"></canvas></div></div><h3 style="margin-top:20px">Grafik Energi Kumulatif Tiap Peralatan (waktu aktual)</h3><div class="charts" id="individualCharts"></div><p class="help">Grafik berdasarkan jam mulai dan durasi yang Anda masukkan; setiap peralatan diasumsikan menyala konstan selama durasi tersebut. Tidak memperhitungkan variasi daya aktual atau siklus kerja alat.</p></section>
<script src="https://cdn.jsdelivr.net/npm/chart.js"></script><script>
const result={{result|tojson}};
if(window.Chart){
new Chart(document.getElementById('usageChart'),{type:'bar',data:{labels:result.rows.map(x=>x.device),datasets:[{label:'Wh/hari',data:result.rows.map(x=>x.energy),backgroundColor:'#0c8e80'}]},options:{responsive:true,maintainAspectRatio:false}});
new Chart(document.getElementById('compareChart'),{type:'bar',data:{labels:['Kebutuhan','Produksi PV'],datasets:[{label:'kWh/hari',data:[result.kwh,result.production_daily],backgroundColor:['#ec9b3b','#0c8e80']}]},options:{responsive:true,maintainAspectRatio:false}});
const labels24=Array.from({length:24},(_,h)=>String(h).padStart(2,'0')+':00');
new Chart(document.getElementById('hourlyChart'),{type:'line',data:{labels:labels24,datasets:[{label:'Beban rata-rata (W)',data:result.hourly_load,borderColor:'#087d70',backgroundColor:'#087d7020',fill:true,tension:0}]},options:{responsive:true,maintainAspectRatio:false,scales:{x:{title:{display:true,text:'Pukul'}},y:{beginAtZero:true}}}});
const host=document.getElementById('individualCharts');
result.rows.forEach(item=>{const wrap=document.createElement('div');wrap.className='chart';const title=document.createElement('h3');title.textContent=item.device;const cv=document.createElement('canvas');wrap.append(title,cv);host.append(wrap);
const overlap=(h)=>{let sum=0;for(const k of [0,1]){const start=item.start_hour-24*k;const end=start+item.hours;sum+=Math.max(0,Math.min(h,end)-Math.max(0,start));}return sum;};
const labels=Array.from({length:25},(_,h)=>String(h).padStart(2,'0')+':00');const values=Array.from({length:25},(_,h)=>+(item.load*overlap(h)).toFixed(3));
new Chart(cv,{type:'line',data:{labels,datasets:[{label:'Energi kumulatif (Wh)',data:values,borderColor:'#087d70',backgroundColor:'#087d7020',fill:true,tension:0}]},options:{responsive:true,maintainAspectRatio:false,plugins:{legend:{display:false}},scales:{x:{title:{display:true,text:'Pukul (00.00–24.00)'}},y:{beginAtZero:true}}}});});
}
</script>
{% endif %}
<script>
function setManualBrandVisibility(){
  document.getElementById('manualPanelBrandBlock').hidden=(document.getElementById('panel_product').value!=='manual');
}
function selectPanelProduct(){
  const select=document.getElementById('panel_product');
  setManualBrandVisibility();
  const option=select.options[select.selectedIndex];
  const note=document.getElementById('panel_price_note');
  if(select.value==='manual'){
    note.textContent='Mode manual: masukkan merek/daya/harga sesuai survei penjual.';
    return;
  }
  document.getElementById('panel_capacity').value=option.dataset.wp;
  document.getElementById('panel_price').value=option.dataset.price;
  note.textContent='Referensi katalog 24 November 2026; bisa diedit. Periksa harga dan stok terkini.';
}
function panelCapacityChanged(){
  const select=document.getElementById('panel_product');
  const option=select.options[select.selectedIndex];
  const capacity=document.getElementById('panel_capacity').value;
  if(select.value!=='manual' && option.dataset.wp!==capacity){
    select.value='manual';
    setManualBrandVisibility();
    document.getElementById('panel_price_note').textContent='Wp diubah. Produk disetel ke manual; periksa harga satuan.';
  }
}
function addRow(){const body=document.getElementById('deviceRows');if(body.rows.length>=100){alert('Maksimal 100 peralatan');return;}const tr=document.createElement('tr');tr.innerHTML='<td data-label="Peralatan"><input aria-label="Nama peralatan" name="device[]" maxlength="100" required placeholder="Nama alat"></td><td data-label="Daya (W)"><input aria-label="Daya peralatan dalam watt" name="power[]" type="number" min="0" max="100000" step="any" value="50" required></td><td data-label="Jumlah"><input aria-label="Jumlah peralatan" name="quantity[]" type="number" min="1" max="1000" value="1" required></td><td data-label="Jam/hari"><input aria-label="Durasi pemakaian jam per hari" name="hours[]" type="number" min="0" max="24" step="any" value="4" required></td><td data-label="Mulai (jam)"><input aria-label="Jam mulai pemakaian" name="start_hour[]" type="number" min="0" max="23.99" step="0.25" value="8" required></td><td data-label="Aksi"><button type="button" class="secondary" onclick="removeRow(this)">Hapus peralatan</button></td>';body.append(tr)}
function removeRow(btn){const body=document.getElementById('deviceRows');if(body.rows.length<=1){alert('Minimal satu peralatan');return;}btn.closest('tr').remove()}
function updatePanelMode(){
  const mode=document.getElementById('panel_mode').value;
  const block=document.getElementById('manualPanelGroup');
  const count=document.getElementById('manual_panel_count');
  block.hidden=(mode!=='manual');
  count.disabled=(mode!=='manual');
  count.required=(mode==='manual');
}
updatePanelMode();
setManualBrandVisibility();
</script></main><footer>SolarCalc • Perhitungan untuk studi awal, bukan desain instalasi final</footer></body></html>
'''
HISTORY_HTML=BASE_HEAD+'''
<section class="card"><h2>Riwayat Simulasi</h2><p class="help">{% if multiuser %}Hanya simulasi milik akun Anda yang ditampilkan.{% else %}Data lama tetap tersedia; simulasi baru menyimpan ringkasan biaya dan rekomendasi.{% endif %}</p>
{% if records %}<div class="scroll history-scroll"><table class="devices history-table"><thead><tr><th>No. / Waktu</th><th>Sistem</th><th>Beban (W)</th><th>Energi (Wh/hari)</th><th>Panel</th><th>Biaya investasi</th><th>Aksi</th></tr></thead><tbody>
{% for r in records %}<tr><td data-label="No. / Waktu"><div>#{{r.user_number if multiuser else r.id}}<br><small>{{r.created_at}}</small></div></td><td data-label="Sistem">{{r.system_type}}</td><td data-label="Beban (W)">{{r.total_load|num}}</td><td data-label="Energi (Wh/hari)">{{r.total_energy|num}}</td><td data-label="Panel">{{r.panel_count}} × {{r.panel|num}} Wp{% if r.extras.get('panel_brand') and r.extras.panel_brand!='Manual / belum ditentukan' %}<br><small>{{r.extras.panel_brand}}{% if r.extras.get('panel_product')!='manual' %} — {{r.extras.panel_model}}{% endif %}</small>{% endif %}</td><td data-label="Biaya investasi">{% if r.extras.get('total_cost') is not none %}Rp {{r.extras.total_cost|num}}{% else %}—{% endif %}</td><td data-label="Aksi"><a class="btn report-link" href="{{url_for('simulation_report',record_id=r.id)}}" target="_blank" rel="noopener">Laporan</a> <form method="post" style="display:inline" action="{{url_for('delete_history',record_id=r.id)}}" onsubmit="return confirm('Hapus simulasi ini?')"><input type="hidden" name="csrf_token" value="{{csrf_token}}"><button type="submit" class="danger">Hapus</button></form></td></tr>{% endfor %}
</tbody></table></div>{% else %}<p>Belum ada riwayat simulasi.</p>{% endif %}</section></main><footer>SolarCalc • Riwayat per akun pengguna</footer></body></html>
'''

REPORT_HTML='''<!doctype html><html lang="id"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Laporan SolarCalc #{{ report.user_number if multiuser else report.id }}</title><style>
*{box-sizing:border-box}body{font:14px/1.5 Arial,sans-serif;color:#192e39;background:#edf3f5;margin:0}
.page{max-width:900px;background:white;margin:25px auto;padding:32px 38px;box-shadow:0 8px 30px #11283e19}
h1{font-size:23px;margin:0;color:#125f61}h2{font-size:16px;padding-bottom:6px;margin:24px 0 10px;border-bottom:2px solid #c7dcdf}
p{margin:6px 0}.muted{color:#56707b}.summary{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin:17px 0}.summary>div{background:#f0f8f8;padding:10px;border-radius:6px}
table{width:100%;border-collapse:collapse;margin:12px 0}th,td{border:1px solid #ccdadd;padding:7px 9px;text-align:left;vertical-align:top}th{background:#edf6f6}ul{padding-left:22px}li{margin:6px 0}.note{font-size:12px;color:#59707a;background:#f3f8f9;padding:10px;margin:16px 0;border-left:3px solid #668c92}
.btn{background:#0a7569;color:white;border:0;padding:10px 17px;cursor:pointer;text-decoration:none;border-radius:7px;font-weight:bold;display:inline-block}.action{display:flex;gap:12px;margin-bottom:12px}

/* Penyesuaian tampilan laporan ketika dibuka dari HP; tata letak cetak tetap A4. */
@media screen and (max-width:700px){
 body{background:#fff;font-size:13px}
 .page{margin:0 auto;padding:16px 12px;box-shadow:none;max-width:100%;overflow-x:hidden}
 h1{font-size:19px;line-height:1.3;overflow-wrap:anywhere}
 h2{font-size:15px;margin:18px 0 8px}
 .summary{grid-template-columns:minmax(0,1fr);gap:7px}
 .action{display:grid;grid-template-columns:minmax(0,1fr);gap:8px}
 .action .btn{width:100%;min-height:44px;display:flex;justify-content:center;align-items:center;text-align:center}
 table{display:block;max-width:100%;overflow-x:auto;-webkit-overflow-scrolling:touch;overscroll-behavior-inline:contain}
 th,td{min-width:100px;padding:7px;font-size:12px;overflow-wrap:anywhere}
 p,li{overflow-wrap:anywhere}
}
@page{size:A4;margin:12mm}
@media print{
 body{background:#fff;font-size:11px;line-height:1.45}
 .page{margin:0;padding:0;max-width:none;box-shadow:none}
 .no-print{display:none!important}
 h1{font-size:21px;line-height:1.25}
 h2{font-size:15px;margin:18px 0 8px;padding-bottom:5px;break-after:avoid-page;page-break-after:avoid}
 p{margin:5px 0}
 table{margin:10px 0}
 th,td{padding:6px 8px;line-height:1.42;overflow-wrap:anywhere}
 .summary{gap:8px;margin:12px 0;break-inside:avoid;page-break-inside:avoid}
 .summary>div{padding:8px 9px}
 ul{padding-left:20px;margin:8px 0}
 li{margin:4px 0;line-height:1.43;break-inside:avoid;page-break-inside:avoid}
 tr{break-inside:avoid;page-break-inside:avoid}
 h2.report-results{break-before:page;page-break-before:always}
 .note{font-size:11px;line-height:1.4;margin:11px 0 0;padding:9px 10px;break-inside:avoid;page-break-inside:avoid}
 a{color:inherit;text-decoration:none}
}
</style></head><body><div class="page">
<div class="action no-print"><button type="button" class="btn" onclick="window.print()">Cetak / Simpan sebagai PDF</button><a class="btn" href="{{url_for('history')}}">Kembali ke Riwayat</a></div>
<h1>LAPORAN HASIL SIMULASI PLTS — SOLARCALC</h1>
<p class="muted">Simulasi perencanaan awal PLTS On-grid dan Off-grid</p>
<p><b>Nomor simulasi:</b> #{{report.user_number if multiuser else report.id}} &nbsp; | &nbsp; <b>Tanggal:</b> {{report.created_at}} &nbsp; | &nbsp; <b>Jenis sistem:</b> {{'Off-grid' if report.system_type=='offgrid' else 'On-grid'}}</p>
<h2>1. Asumsi Input</h2>
<table><tbody><tr><th>Jam matahari efektif</th><td>{{report.sun|num}} jam/hari</td><th>Performance ratio</th><td>{{report.performance|num}}</td></tr>
<tr><th>Daya panel per unit</th><td>{{report.panel|num}} Wp</td><th>Jumlah panel disimulasikan</th><td>{{report.panel_count}} unit ({{'Manual' if report.get('panel_mode')=='manual' else 'Otomatis'}})</td></tr>
<tr><th>Rekomendasi panel minimum</th><td colspan="3">{{report.recommended_panel_count}} unit ({{report.pv|num}} Wp minimum)</td></tr>
{% if report.get('panel_brand') and report.panel_brand!='Manual / belum ditentukan' %}
<tr><th>Merek / model modul</th><td colspan="3">{{report.panel_brand}}{% if report.get('panel_product')!='manual' %} — {{report.panel_model}}{% endif %} ({{report.panel|num}} Wp)</td></tr>
{% endif %}
{% if report.get('panel_price') is not none %}
<tr><th>Harga digunakan per unit</th><td>Rp {{report.panel_price|num}}</td><th>Biaya seluruh panel</th><td>Rp {{report.cost_panels|num}}</td></tr>
{% if report.get('panel_product') and report.panel_product!='manual' %}
{% if report.get('panel_catalog_price') is not none %}
<tr><th>Harga katalog (referensi)</th><td>Rp {{report.panel_catalog_price|num}}</td><th>Status harga</th><td>{% if report.panel_price_changed %}Disesuaikan pengguna{% else %}Sesuai contoh katalog{% endif %}</td></tr>
{% endif %}
<tr><th>Dasar harga estimasi</th><td colspan="3">
{% if report.panel_price_changed %}Harga yang digunakan (Rp {{report.panel_price|num}}/unit) telah disesuaikan oleh pengguna; berbeda dari contoh katalog (Rp {{report.panel_catalog_price|num}}/unit). Harga pilihan pengguna belum diverifikasi sebagai penawaran penjual.
{% elif report.get('panel_catalog_price') is not none %}Harga yang digunakan sama dengan contoh katalog saat referensi dicatat; bukan jaminan harga pasar saat ini.
{% else %}Harga panel tersimpan, tetapi data pembanding harga katalog historis tidak tersedia. Status penyesuaian harga tidak dapat dipastikan.
{% endif %}</td></tr>
{% if report.get('panel_price_reference_source') %}
<tr><th>Referensi produk / katalog</th><td colspan="3">{{report.get('panel_price_reference_date') or 'Tanggal tidak tercatat'}} — {{report.panel_price_reference_source}} (referensi produk, bukan verifikasi harga akhir)</td></tr>
{% endif %}
{% else %}
<tr><th>Dasar harga estimasi</th><td colspan="3">Harga panel Rp {{report.panel_price|num}}/unit diisi secara manual oleh pengguna, tanpa pilihan harga katalog. Harga tersebut belum diverifikasi dengan penjual.</td></tr>
{% endif %}
{% endif %}
{% if report.system_type=='offgrid' %}<tr><th>Tegangan bank baterai</th><td>{{report.battery_voltage|num}} V</td><th>Hari cadangan</th><td>{{report.get('autonomy_days', '—')|num}}</td></tr>
<tr><th>DoD / Efisiensi baterai</th><td colspan="3">{{report.get('dod','—')|num}} / {{report.get('battery_efficiency','—')|num}}</td></tr>{% endif %}
{% if report.get('tariff') is not none %}<tr><th>Asumsi tarif PLN</th><td>Rp {{report.tariff|num}} / kWh</td><th>Fraksi konsumsi sendiri</th><td>{{(report.self_consumption*100)|num}}%</td></tr>{% endif %}
{% if report.get('annual_maintenance_pct') is not none %}<tr><th>Perawatan tahunan</th><td colspan="3">{{report.annual_maintenance_pct|num}}% dari investasi (asumsi)</td></tr>{% endif %}
</tbody></table>
<h2>2. Daftar Peralatan</h2>
<table><thead><tr><th>Peralatan</th><th>Daya/unit (W)</th><th>Jumlah</th><th>Jam/hari</th><th>Mulai (jam)</th><th>Energi (Wh/hari)</th></tr></thead><tbody>
{% for x in rows %}<tr><td>{{x.get('device','—')}}</td><td>{{x.get('power',0)|num}}</td><td>{{x.get('quantity',0)|num}}</td><td>{{x.get('hours',0)|num}}</td><td>{{x.get('start_hour','—')|num}}</td><td>{{x.get('energy',0)|num}}</td></tr>{% endfor %}
</tbody></table>
<h2 class="report-results">3. Hasil Perhitungan</h2>
<div class="summary"><div>Beban terpasang<br><b>{{report.total_load|num}} W</b></div><div>Kebutuhan energi harian<br><b>{{report.total_energy|num}} Wh</b></div>
<div>Kebutuhan PV minimal<br><b>{{report.pv|num}} Wp</b></div><div>PV dipasang (simulasi)<br><b>{{report.panel_count}} × {{report.panel|num}} Wp</b></div>
<div>Estimasi inverter<br><b>{{report.inverter|num}} W</b></div><div>Produksi PV harian<br><b>{{report.production_daily|num}} kWh</b></div></div>
<table><tbody><tr><th>Selisih energi produksi − kebutuhan</th><td>{{report.energy_surplus_kwh|num}} kWh/hari</td></tr>
<tr><th>Margin energi</th><td>{{report.energy_margin_pct|num}}%</td></tr><tr><th>Indikator</th><td>{% if report.energy_status=='defisit' %}Defisit energi{% elif report.energy_status=='margin_rendah' %}Surplus dengan margin rendah{% else %}Surplus berdasarkan asumsi{% endif %}</td></tr>
{% if report.system_type=='offgrid' %}<tr><th>Baterai minimum hitung</th><td>{{report.battery_ah|num}} Ah / {{report.battery_wh|num}} Wh</td></tr>
{% if report.get('installed_battery_wh') %}<tr><th>Kapasitas baterai nominal terpasang</th><td>{{report.installed_battery_ah|num}} Ah / {{report.installed_battery_wh|num}} Wh ({{report.battery_units}} unit)</td></tr>{% endif %}
<tr><th>Charge controller (kelas)</th><td>{{report.get('controller_rating','—')|num}} A</td></tr>
{% else %}<tr><th>Penghematan kotor (estimasi)</th><td>{% if report.get('gross_savings') is not none %}Rp {{report.gross_savings|num}}/bulan{% else %}—{% endif %}</td></tr>
<tr><th>Balik modal sederhana</th><td>{% if report.get('payback') is not none %}{{report.payback|num}} tahun{% else %}Tidak tersedia / tidak tercapai{% endif %}</td></tr>{% endif %}
{% if report.system_type=='ongrid' %}<tr><th>Penghematan bersih/bulan (estimasi)</th><td>{% if report.get('net_savings_monthly') is not none %}Rp {{report.net_savings_monthly|num}}{% else %}—{% endif %}</td></tr>{% endif %}
<tr><th>Estimasi biaya investasi awal</th><td>{% if report.get('total_cost') is not none %}Rp {{report.total_cost|num}}{% else %}Tidak tersedia pada riwayat lama{% endif %}</td></tr>
</tbody></table>
<h2>4. Peringatan Teknis</h2>
{% if report.technical_warnings %}<ul>{% for w in report.technical_warnings %}<li>{{w}}</li>{% endfor %}</ul>{% else %}<p class="muted">Peringatan teknis detail tidak tersimpan pada riwayat lama.</p>{% endif %}
<h2>5. Rekomendasi</h2>
{% if report.recommendations %}<ul>{% for r in report.recommendations %}<li>{{r}}</li>{% endfor %}</ul>{% else %}<p class="muted">Rekomendasi detail tidak tersimpan pada riwayat lama.</p>{% endif %}
<div class="note"><b>Batasan simulasi:</b> Produksi energi memakai jam matahari efektif dan performance ratio konstan. Margin harian tidak menjamin pasokan setiap jam. Perhitungan belum menggantikan pemeriksaan datasheet, proteksi, keamanan, aturan interkoneksi, atau survei lokasi. Laporan dibuat dari data simulasi yang tersimpan, bukan pengukuran lapangan.</div>
</div></body></html>'''


def prepare_report(record):
    """Baca laporan dari database, kompatibel dengan data lama tanpa extras_json."""
    report=dict(record)
    try:
        extras=json.loads(report.get('extras_json') or '{}')
        if not isinstance(extras,dict):
            extras={}
    except (ValueError,TypeError):
        extras={}
    try:
        rows=json.loads(report.get('details_json') or '[]')
        if not isinstance(rows,list):
            rows=[]
    except (ValueError,TypeError):
        rows=[]
    report.update(extras)
    report['rows']=rows
    # Baca harga historis dari extras_json: jangan memakai harga katalog TERKINI
    # untuk mengklaim apa yang dipilih pada simulasi lama.
    try:
        report['panel_price_changed'] = bool(
            report.get('panel_product') not in (None, 'manual')
            and report.get('panel_price') is not None
            and report.get('panel_catalog_price') is not None
            and not math.isclose(float(report['panel_price']),
                                 float(report['panel_catalog_price']),
                                 rel_tol=0, abs_tol=0.005)
        )
    except (TypeError, ValueError):
        report['panel_price_changed'] = False
    estimated_prod=report['panel_count']*report['panel']*report['sun']*report['performance']/1000
    report.setdefault('production_daily',round(estimated_prod,3))
    report.setdefault('panel_mode','auto')
    report.setdefault('recommended_panel_count',math.ceil(report['pv']/report['panel']))
    demand_kwh=report['total_energy']/1000
    surplus=estimated_prod-demand_kwh
    margin=100*surplus/demand_kwh if demand_kwh else 0
    report.setdefault('energy_surplus_kwh',round(surplus,4))
    report.setdefault('energy_margin_pct',round(margin,2))
    report.setdefault('energy_status','defisit' if surplus < -1e-9 else ('margin_rendah' if margin < 10 else 'surplus'))
    report.setdefault('technical_warnings',[])
    report.setdefault('recommendations',[])
    # Koreksi teks pada laporan lama dilakukan hanya saat dirender.
    # Kolom di database dan isi riwayat tidak diubah.
    def fmt_id(value, decimals=2):
        rendered = f'{float(value):,.{decimals}f}'
        if decimals:
            rendered = rendered.rstrip('0').rstrip('.')
        return rendered.replace(',', '_').replace('.', ',').replace('_', '.')

    warnings=report.get('technical_warnings') or []
    if isinstance(warnings,list):
        corrected=[]
        for message in warnings:
            if not isinstance(message,str):
                continue
            if message.startswith('DEFISIT ENERGI:'):
                deficit=abs(report['energy_surplus_kwh'])
                message=(f'DEFISIT ENERGI: estimasi produksi kurang {fmt_id(deficit,3)} kWh/hari '
                         f'({fmt_id(deficit*1000,0)} Wh/hari) dari kebutuhan. '
                         'Tambahkan kapasitas panel atau kurangi beban dan lakukan simulasi ulang.')
            elif message.startswith('MARGIN PRODUKSI RENDAH:'):
                message=(f'MARGIN PRODUKSI RENDAH: cadangan energi hanya {fmt_id(report["energy_margin_pct"])}% '
                         f'({fmt_id(report["energy_surplus_kwh"],3)} kWh/hari; '
                         f'{fmt_id(report["energy_surplus_kwh"]*1000,0)} Wh/hari). '
                         'Ambang perhatian simulasi: 10%. '
                         'Periksa sensitivitas terhadap cuaca, shading, suhu, dan variasi performance ratio.')
            elif message.startswith('Estimasi surplus energi'):
                message=(f'Estimasi surplus energi {fmt_id(report["energy_surplus_kwh"],3)} kWh/hari '
                         f'({fmt_id(report["energy_surplus_kwh"]*1000,0)} Wh/hari; '
                         f'{fmt_id(report["energy_margin_pct"])}% dari kebutuhan); '
                         'surplus rata-rata bukan jaminan ketersediaan energi setiap saat.')
            corrected.append(message)
        report['technical_warnings']=corrected

    # Bersihkan format Inggris pada rekomendasi yang tersimpan di riwayat lama.
    import re
    recs=report.get('recommendations') or []
    if isinstance(recs,list):
        new_recs=[]
        for item in recs:
            if not isinstance(item,str):
                continue
            item=re.sub(r'(?<!\d)(\d{1,3}(?:,\d{3})+)(?=\s(?:Wp|W|Wh|Ah)\b)',
                        lambda m: m.group(1).replace(',', '.'),item)
            item=re.sub(r'(?<!\d)(\d+)\.(\d{1,2})(?=\sA\b)',r'\1,\2',item)
            new_recs.append(item)
        report['recommendations']=new_recs
    return report

@app.route('/report/<int:record_id>')
def simulation_report(record_id):
    with get_db() as db:
        if MULTIUSER:
            record=db.execute('SELECT * FROM simulations WHERE id=? AND user_id=?',
                              (record_id,g.user['id'])).fetchone()
        else:
            record=db.execute('SELECT * FROM simulations WHERE id=?',(record_id,)).fetchone()
    if record is None:
        abort(404,description='Simulasi tidak ditemukan.')
    report=prepare_report(dict(record))
    return render_template_string(REPORT_HTML,report=report,rows=report['rows'])

def csrf_token():
    if 'csrf_token' not in session:
        session['csrf_token']=secrets.token_urlsafe(32)
    return session['csrf_token']

def check_csrf():
    if not secrets.compare_digest(str(session.get('csrf_token','')),str(request.form.get('csrf_token',''))) or not session.get('csrf_token'):
        abort(400,description='Token formulir tidak valid. Muat ulang halaman dan coba lagi.')

# Login dan registrasi mandiri. Registrasi publik dapat dibatasi kode undangan
# SOLARCALC_REGISTRATION_CODE untuk mencegah akun spam pada hosting gratis.
AUTH_LOGIN_HTML = BASE_HEAD + '''
<section class="card auth-card"><h2>Masuk ke SolarCalc</h2>
<p class="help">Riwayat simulasi hanya dapat dilihat oleh pemilik akun.</p>
<form method="post" action="{{url_for('login')}}">
<input type="hidden" name="csrf_token" value="{{csrf_token()}}">
<label for="username">Username</label><input id="username" name="username" required
 minlength="3" maxlength="30" autocomplete="username" autocapitalize="none">
<label for="password">Password</label><input id="password" name="password"
 type="password" required autocomplete="current-password">
<button type="submit">Masuk</button></form>
<p class="auth-help">Belum punya akun? <a href="{{url_for('register')}}">Daftar akun</a></p>
</section></main><footer>SolarCalc • Login pribadi</footer></body></html>
'''
AUTH_REGISTER_HTML = BASE_HEAD + '''
<section class="card auth-card"><h2>Daftar Akun SolarCalc</h2>
<p class="help">Gunakan nama pengguna unik (3–30 karakter: huruf kecil, angka, garis bawah)
 dan password minimal 12 karakter.</p>
{% if registration_available %}
<form method="post" action="{{url_for('register')}}">
<input type="hidden" name="csrf_token" value="{{csrf_token()}}">
<label for="username">Username</label><input id="username" name="username" required
 minlength="3" maxlength="30" pattern="[a-z0-9_]+" autocomplete="username" autocapitalize="none">
<label for="password">Password</label><input id="password" name="password" type="password"
 required minlength="12" maxlength="128" autocomplete="new-password">
<label for="confirm_password">Ulangi password</label><input id="confirm_password" name="confirm_password"
 type="password" required minlength="12" maxlength="128" autocomplete="new-password">
{% if invite_required %}<label for="registration_code">Kode undangan</label><input id="registration_code"
 name="registration_code" type="password" required autocomplete="off">{% endif %}
<button type="submit">Buat Akun</button></form>
{% else %}<p class="notice">Pendaftaran baru belum dibuka. Hubungi pemilik SolarCalc.</p>{% endif %}
<p class="auth-help"><a href="{{url_for('login')}}">Kembali ke login</a></p>
</section></main><footer>SolarCalc • Akun terpisah</footer></body></html>
'''

@app.route('/login', methods=['GET','POST'])
def login():
    if not MULTIUSER:
        return redirect(url_for('index'))
    if g.user is not None:
        return redirect(url_for('index'))
    if request.method == 'POST':
        check_csrf()
        username = (request.form.get('username') or '').strip().lower()
        password = request.form.get('password') or ''
        # Pembatasan percobaan login melalui SQLite (bertahan saat worker di-reload).
        import hashlib
        ip = request.remote_addr or 'unknown'
        attempt_key = hashlib.sha256(f'{username}|{ip}'.encode()).hexdigest()
        now = time()
        with get_db() as db:
            attempt = db.execute('SELECT * FROM auth_attempts WHERE attempt_key=?',
                                 (attempt_key,)).fetchone()
            if attempt and attempt['blocked_until'] > now:
                flash('Terlalu banyak percobaan login. Coba kembali sekitar 15 menit.', 'error')
                return render_template_string(AUTH_LOGIN_HTML), 429
            user = db.execute('SELECT id,password_hash FROM users WHERE username=?',
                              (username,)).fetchone()
            password_ok = bool(user and check_password_hash(user['password_hash'], password))
            if password_ok:
                db.execute('DELETE FROM auth_attempts WHERE attempt_key=?', (attempt_key,))
            else:
                attempts = (attempt['attempts'] if attempt and now-attempt['updated_at'] < 900 else 0) + 1
                blocked_until = now + 900 if attempts >= 8 else 0
                db.execute('''INSERT INTO auth_attempts (attempt_key,attempts,blocked_until,updated_at)
                     VALUES (?,?,?,?) ON CONFLICT(attempt_key) DO UPDATE SET
                     attempts=excluded.attempts,blocked_until=excluded.blocked_until,
                     updated_at=excluded.updated_at''', (attempt_key,attempts,blocked_until,now))
        if password_ok:
            session.clear()
            session['user_id'] = user['id']
            session.permanent = True
            flash('Login berhasil.')
            return redirect(url_for('index'))
        flash('Username atau password tidak sesuai.', 'error')
    return render_template_string(AUTH_LOGIN_HTML)

@app.route('/register', methods=['GET','POST'])
def register():
    if not MULTIUSER:
        return redirect(url_for('index'))
    if g.user is not None:
        return redirect(url_for('index'))
    # Jika hosting aktif, pendaftaran hanya via kode undangan (atau buat user CLI).
    registration_available = bool(not PRODUCTION or len(REGISTRATION_CODE) >= 16)
    if request.method == 'POST':
        check_csrf()
        if not registration_available:
            abort(403)
        username = (request.form.get('username') or '').strip().lower()
        password = request.form.get('password') or ''
        confirmation = request.form.get('confirm_password') or ''
        code = request.form.get('registration_code') or ''
        if PRODUCTION and not secrets.compare_digest(code, REGISTRATION_CODE):
            flash('Kode undangan tidak valid.', 'error')
        elif not re.fullmatch(r'[a-z0-9_]{3,30}', username):
            flash('Username harus 3–30 karakter, hanya huruf kecil, angka, dan garis bawah.', 'error')
        elif not 12 <= len(password) <= 128:
            flash('Password harus antara 12–128 karakter.', 'error')
        elif password != confirmation:
            flash('Konfirmasi password tidak sama.', 'error')
        else:
            try:
                with get_db() as db:
                    db.execute('INSERT INTO users (username,password_hash,created_at) VALUES (?,?,?)',
                               (username, generate_password_hash(password),datetime.utcnow().isoformat()))
                flash('Pendaftaran berhasil. Silakan login.')
                return redirect(url_for('login'))
            except sqlite3.IntegrityError:
                flash('Username sudah digunakan. Pilih nama lain.', 'error')
    return render_template_string(AUTH_REGISTER_HTML,
        registration_available=registration_available,invite_required=PRODUCTION)

@app.route('/logout', methods=['POST'])
def logout():
    if MULTIUSER:
        check_csrf()
        session.clear()
        return redirect(url_for('login'))
    return redirect(url_for('index'))

@app.route('/',methods=['GET','POST'])
def index():
    result=None; simulation_id=None
    values=request.form if request.method=='POST' else {}
    items=DEFAULT_ITEMS
    if request.method=='POST':
        check_csrf()
        try:
            result=calculate(request.form)
            simulation_id=save_simulation(result)
            items=result['rows']
        except (ValueError,TypeError,OverflowError,IndexError) as exc:
            flash(str(exc),'error')
            names=request.form.getlist('device[]')
            powers=request.form.getlist('power[]')
            quantities=request.form.getlist('quantity[]')
            hours=request.form.getlist('hours[]')
            starts=request.form.getlist('start_hour[]')
            items=[{'device':n,'power':powers[i] if i<len(powers) else '0',
                    'quantity':quantities[i] if i<len(quantities) else '1',
                    'hours':hours[i] if i<len(hours) else '1',
                    'start_hour':starts[i] if i<len(starts) else '0'} for i,n in enumerate(names)] or DEFAULT_ITEMS
    return render_template_string(HOME_HTML,result=result,simulation_id=simulation_id,
      display_simulation_number=(result.get('user_number') if result and MULTIUSER else simulation_id),
      items=items,csrf_token=csrf_token(),val=lambda key:values.get(key,DEFAULTS[key]))

@app.route('/history')
def history():
    with get_db() as db:
        if MULTIUSER:
            records=[dict(r) for r in db.execute(
                'SELECT * FROM simulations WHERE user_id=? ORDER BY id DESC LIMIT 500',
                (g.user['id'],))]
        else:
            records=[dict(r) for r in db.execute('SELECT * FROM simulations ORDER BY id DESC LIMIT 500')]
    for r in records:
        try:r['extras']=json.loads(r.get('extras_json') or '{}')
        except (ValueError,TypeError):r['extras']={}
    return render_template_string(HISTORY_HTML,records=records,csrf_token=csrf_token())

@app.route('/history/delete/<int:record_id>',methods=['POST'])
def delete_history(record_id):
    check_csrf()
    with get_db() as db:
        if MULTIUSER:
            cur=db.execute('DELETE FROM simulations WHERE id=? AND user_id=?',
                           (record_id,g.user['id']))
        else:
            cur=db.execute('DELETE FROM simulations WHERE id=?',(record_id,))
    flash('Riwayat berhasil dihapus.' if cur.rowcount else 'Riwayat tidak ditemukan.')
    return redirect(url_for('history'))

if __name__=='__main__':
    app.run(debug=os.environ.get('SOLARCALC_DEBUG')=='1')
