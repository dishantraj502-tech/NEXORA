from flask import Flask, request, redirect, url_for, render_template_string, make_response, session
import sqlite3
import math
import os
import csv
from datetime import datetime, timedelta
from werkzeug.security import generate_password_hash, check_password_hash

app = Flask(__name__)
app.secret_key = os.environ.get("NEXORA_SECRET_KEY", "by-nexora-local-app-change-this-key")
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax")
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(minutes=30)
app.config["SESSION_REFRESH_EACH_REQUEST"] = True
# Keep the database beside this Python file. Set NEXORA_DB_PATH only if your
# existing nexora.db is stored in a different folder.
APP_DIR = os.path.dirname(os.path.abspath(__file__))
_script_db = os.path.join(APP_DIR, "nexora.db")
_working_db = os.path.join(os.getcwd(), "nexora.db")
# Prefer an already-existing database in either historical launch location.
# Never create a second empty database just because the working directory changed.
DB = os.environ.get("NEXORA_DB_PATH") or (
    _script_db if os.path.isfile(_script_db) else
    _working_db if os.path.isfile(_working_db) else _script_db
)


# ---------------- DATABASE ----------------

def connect_db():
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db():
    # Non-destructive initialization: CREATE TABLE IF NOT EXISTS only.
    # Existing rows and tables are never dropped, reset, or overwritten.
    os.makedirs(os.path.dirname(os.path.abspath(DB)), exist_ok=True)
    conn = connect_db()

    conn.execute("""
        CREATE TABLE IF NOT EXISTS products (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            cost REAL NOT NULL CHECK(cost >= 0),
            selling REAL NOT NULL CHECK(selling >= 0),
            stock INTEGER NOT NULL CHECK(stock >= 0)
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS suppliers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            phone TEXT,
            email TEXT,
            address TEXT,
            company TEXT
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS customers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            phone TEXT,
            email TEXT,
            address TEXT,
            company TEXT
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS sales (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            invoice_no TEXT NOT NULL UNIQUE,
            customer_id INTEGER,
            customer_name TEXT NOT NULL,
            sale_date TEXT NOT NULL,
            subtotal REAL NOT NULL,
            discount REAL NOT NULL DEFAULT 0,
            total REAL NOT NULL,
            payment_method TEXT NOT NULL,
            payment_status TEXT NOT NULL,
            FOREIGN KEY(customer_id) REFERENCES customers(id) ON DELETE SET NULL
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS app_settings (
            setting_key TEXT PRIMARY KEY,
            setting_value TEXT NOT NULL DEFAULT ''
        )
    """)

    # Additive migrations: preserve every existing invoice and its values.
    existing_columns = {row[1] for row in conn.execute("PRAGMA table_info(sales)").fetchall()}
    sales_tax_columns = {
        "taxable_amount": "REAL NOT NULL DEFAULT 0",
        "tax_type": "TEXT NOT NULL DEFAULT 'None'",
        "tax_rate": "REAL NOT NULL DEFAULT 0",
        "cgst_amount": "REAL NOT NULL DEFAULT 0",
        "sgst_amount": "REAL NOT NULL DEFAULT 0",
        "igst_amount": "REAL NOT NULL DEFAULT 0",
        "tax_total": "REAL NOT NULL DEFAULT 0",
    }
    for column, definition in sales_tax_columns.items():
        if column not in existing_columns:
            conn.execute(f"ALTER TABLE sales ADD COLUMN {column} {definition}")

    default_settings = {
        "business_name": "NEXORA",
        "business_gstin": "",
        "business_address": "",
        "business_state": "Bihar",
        "business_state_code": "10",
        "gst_enabled": "0",
        "default_gst_rate": "18",
    }
    for key, value in default_settings.items():
        conn.execute(
            "INSERT OR IGNORE INTO app_settings(setting_key, setting_value) VALUES(?,?)",
            (key, value)
        )

    conn.execute("""
        CREATE TABLE IF NOT EXISTS sale_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sale_id INTEGER NOT NULL,
            product_id INTEGER,
            product_name TEXT NOT NULL,
            quantity INTEGER NOT NULL,
            unit_price REAL NOT NULL,
            unit_cost REAL NOT NULL,
            line_total REAL NOT NULL,
            FOREIGN KEY(sale_id) REFERENCES sales(id) ON DELETE CASCADE,
            FOREIGN KEY(product_id) REFERENCES products(id) ON DELETE SET NULL
        )
    """)

    # Login accounts are stored separately; existing business tables are untouched.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL UNIQUE COLLATE NOCASE,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL CHECK(role IN ('Admin','Manager','Employee')),
            active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)

    # Security additions: failed-login tracking and account activity history.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS login_attempts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL,
            ip_address TEXT NOT NULL,
            failed_attempts INTEGER NOT NULL DEFAULT 0,
            locked_until TEXT,
            updated_at TEXT NOT NULL,
            UNIQUE(username, ip_address)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS login_activity (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            username TEXT NOT NULL,
            event TEXT NOT NULL,
            ip_address TEXT,
            occurred_at TEXT NOT NULL,
            FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE SET NULL
        )
    """)
    conn.commit()
    conn.close()


# ---------------- HELPERS ----------------

def finite_number(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("Invalid number")
    return number


def valid_product(form):
    name = form.get("name", "").strip()
    cost = finite_number(form.get("cost", ""))
    selling = finite_number(form.get("selling", ""))
    stock = int(form.get("stock", ""))

    if not name or cost < 0 or selling < 0 or stock < 0:
        raise ValueError("Invalid product")
    return name, cost, selling, stock


def save_customer(form, customer_id=None):
    name = form.get("name", "").strip()
    phone = form.get("phone", "").strip()
    email = form.get("email", "").strip()
    address = form.get("address", "").strip()
    company = form.get("company", "").strip()

    if not name:
        raise ValueError("Customer name is required")

    conn = connect_db()
    if customer_id is None:
        conn.execute("""
            INSERT INTO customers(name, phone, email, address, company)
            VALUES (?, ?, ?, ?, ?)
        """, (name, phone, email, address, company))
    else:
        conn.execute("""
            UPDATE customers
            SET name=?, phone=?, email=?, address=?, company=?
            WHERE id=?
        """, (name, phone, email, address, company, customer_id))
    conn.commit()
    conn.close()


def get_settings(conn=None):
    close_conn = conn is None
    if conn is None:
        conn = connect_db()
    rows = conn.execute("SELECT setting_key, setting_value FROM app_settings").fetchall()
    settings = {row["setting_key"]: row["setting_value"] for row in rows}
    if close_conn:
        conn.close()
    return settings


def save_settings(form):
    business_name = form.get("business_name", "").strip() or "NEXORA"
    gstin = form.get("business_gstin", "").strip().upper()
    address = form.get("business_address", "").strip()
    state = form.get("business_state", "").strip()
    state_code = form.get("business_state_code", "").strip()
    enabled = "1" if form.get("gst_enabled") == "1" else "0"
    rate = finite_number(form.get("default_gst_rate", "18"))
    if not 0 <= rate <= 100:
        raise ValueError("Default GST rate must be between 0 and 100.")
    if gstin and (len(gstin) != 15 or not gstin.isalnum()):
        raise ValueError("GSTIN must contain 15 letters/numbers, or be left blank.")
    if state_code and (not state_code.isdigit() or len(state_code) != 2):
        raise ValueError("State code must contain exactly 2 digits.")
    values = {
        "business_name": business_name,
        "business_gstin": gstin,
        "business_address": address,
        "business_state": state,
        "business_state_code": state_code,
        "gst_enabled": enabled,
        "default_gst_rate": str(rate),
    }
    conn = connect_db()
    conn.executemany(
        "INSERT INTO app_settings(setting_key, setting_value) VALUES(?,?) "
        "ON CONFLICT(setting_key) DO UPDATE SET setting_value=excluded.setting_value",
        list(values.items())
    )
    conn.commit()
    conn.close()


def dashboard_stats():
    conn = connect_db()
    result = conn.execute("""
        SELECT COUNT(*), COALESCE(SUM(stock * cost), 0), COALESCE(SUM(stock), 0),
               COALESCE(SUM(CASE WHEN stock <= 5 THEN 1 ELSE 0 END), 0)
        FROM products
    """).fetchone()
    sales_total = conn.execute("SELECT COALESCE(SUM(total), 0) FROM sales").fetchone()[0]
    customer_count = conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0]
    today_sales = conn.execute(
        "SELECT COALESCE(SUM(total),0) FROM sales WHERE substr(sale_date,1,10)=?",
        (datetime.now().strftime("%d-%m-%Y"),)
    ).fetchone()[0]
    month_prefix = datetime.now().strftime("%m-%Y")
    month_sales = conn.execute(
        "SELECT COALESCE(SUM(total),0) FROM sales WHERE sale_date LIKE ?",
        ("%" + month_prefix + "%",)
    ).fetchone()[0]
    pending_total = conn.execute(
        "SELECT COALESCE(SUM(total),0) FROM sales WHERE payment_status != 'Paid'"
    ).fetchone()[0]
    conn.close()
    return result, sales_total, customer_count, today_sales, month_sales, pending_total


# ---------------- PAGE TEMPLATE ----------------

BASE_STYLE = """
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
*{box-sizing:border-box}
body{margin:0;background:#0b1020;color:#edf0ff;font-family:Arial,sans-serif}
.sidebar{position:fixed;top:0;left:0;bottom:0;width:215px;background:#101629;padding:22px 14px;border-right:1px solid #202a40;overflow:auto}
.logo{font-size:23px;font-weight:bold;margin:5px 8px 25px}.logo span{color:#9270ff}
.nav{display:block;padding:12px;margin:5px 0;color:#aab4cb;text-decoration:none;border-radius:8px}
.nav:hover{background:#29204f;color:#ad96ff}
.main{margin-left:215px;padding:24px}
.panel,.card{background:#151e32;border:1px solid #26324a;border-radius:13px;padding:18px;margin:16px 0}
.cards{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin:20px 0}
.card small{color:#9aa8c1}.number{font-size:24px;font-weight:bold;color:#a78bfa;margin-top:10px}
input,select,textarea{background:#0d1528;color:white;border:1px solid #34415c;border-radius:7px;padding:11px;margin:5px 0;width:100%}
button,.btn{display:inline-block;background:#7653e8;color:white;border:0;padding:10px 14px;border-radius:8px;text-decoration:none;cursor:pointer;font-weight:bold;margin:3px}
.danger{background:#bd3b54}.edit{background:#a87529}.green{color:#4ade80}.orange{color:#fb923c}
.form-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}
.table-wrap{overflow-x:auto}table{width:100%;border-collapse:collapse;min-width:580px}
th,td{text-align:left;padding:11px 9px;border-bottom:1px solid #29344b;font-size:13px}
th{color:#9aa8c1}.muted{color:#9aa8c1}.top{display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap}
.notice{padding:12px;background:#202b43;border-radius:8px;margin:12px 0}
@media print{body{background:#fff;color:#111}.sidebar,.no-print,.btn,button{display:none!important}.main{margin:0!important;padding:0!important}.panel{background:#fff;color:#111;border:0;box-shadow:none}.muted,th{color:#555}td,th{border-color:#ddd}}
@media(max-width:800px){.sidebar{position:relative;width:100%;padding:10px}.logo{margin-bottom:10px}.nav{display:inline-block;padding:8px;font-size:12px}.main{margin:0;padding:13px}.cards{grid-template-columns:repeat(2,1fr)}}
@media(max-width:430px){.form-grid{grid-template-columns:1fr}.number{font-size:20px}}
</style>
"""


DASHBOARD = """
<!doctype html><html><head><title>NEXORA</title>""" + BASE_STYLE + """</head><body>
<div class="sidebar">
<div class="logo">⬡ <span>NEXORA</span></div>
<a class="nav" href="/">▦ Dashboard</a>
<a class="nav" href="/#products">▤ Products</a>
<a class="nav" href="/#suppliers">♙ Suppliers</a>
<a class="nav" href="/customers">👥 Customers</a>
<a class="nav" href="/sales">🧾 Sales & Billing</a>
<a class="nav" href="/tax-settings">🧮 GST & Tax Settings</a>
<a class="nav" href="/gst-report">📑 GST Report</a>
<a class="nav" href="/sales-analytics">📈 Sales Analytics</a>
<a class="nav" href="/reports">📊 Reports</a>
<a class="nav" href="/#alerts">⚠ Stock Alerts</a>
<a class="nav" href="/change-password">🔐 Change Password</a>
{% if current_user and current_user['role']=='Admin' %}<a class="nav" href="/users">👤 User Management</a>{% endif %}
<a class="nav" href="/logout">↪ Logout ({{ current_user['username'] if current_user else '' }})</a>
</div>
<div class="main">
<div class="top"><div><h2>Business Dashboard</h2><span class="muted">Business Management Suite</span></div>
<form method="get"><input name="search" placeholder="Search products..." value="{{ search }}"></form></div>
<div class="cards">
<div class="card"><small>Total Products</small><div class="number">{{ stats[0] }}</div></div>
<div class="card"><small>Stock Value</small><div class="number">₹{{ "%.2f"|format(stats[1]) }}</div></div>
<div class="card"><small>Total Units</small><div class="number">{{ stats[2] }}</div></div>
<div class="card"><small>Low Stock Items</small><div class="number orange">{{ stats[3] }}</div></div>
<div class="card"><small>Total Sales</small><div class="number">₹{{ "%.2f"|format(sales_total) }}</div></div>
<div class="card"><small>Customers</small><div class="number">{{ customer_count }}</div></div>
<div class="card"><small>Today's Sales</small><div class="number">₹{{ "%.2f"|format(today_sales) }}</div></div>
<div class="card"><small>This Month</small><div class="number">₹{{ "%.2f"|format(month_sales) }}</div></div>
<div class="card"><small>Outstanding</small><div class="number orange">₹{{ "%.2f"|format(pending_total) }}</div></div>
</div>

<div class="panel" id="products"><h3>＋ Add Product</h3>
<form action="/add_product" method="post"><div class="form-grid">
<input name="name" placeholder="Product name" required>
<input name="cost" type="number" min="0" step="0.01" placeholder="Purchase price" required>
<input name="selling" type="number" min="0" step="0.01" placeholder="Selling price" required>
<input name="stock" type="number" min="0" step="1" placeholder="Stock quantity" required>
</div><button>Save Product</button></form></div>

<div class="panel"><h3>Product List</h3><div class="table-wrap"><table>
<tr><th>Product</th><th>Cost</th><th>Selling</th><th>Stock</th><th>Profit/unit</th><th>Action</th></tr>
{% for p in products %}<tr><td>{{ p['name'] }}</td><td>₹{{ "%.2f"|format(p['cost']) }}</td><td>₹{{ "%.2f"|format(p['selling']) }}</td><td>{{ p['stock'] }}</td><td class="green">₹{{ "%.2f"|format(p['selling']-p['cost']) }}</td><td><a class="btn edit" href="/edit_product/{{ p['id'] }}">Edit</a><form style="display:inline" method="post" action="/delete_product/{{ p['id'] }}" onsubmit="return confirm('Delete product?')"><button class="danger">Delete</button></form></td></tr>
{% else %}<tr><td colspan="6">No products found.</td></tr>{% endfor %}
</table></div></div>

<div class="panel" id="suppliers"><h3>＋ Add Supplier</h3>
<form action="/add_supplier" method="post"><div class="form-grid">
<input name="name" placeholder="Supplier name" required><input name="phone" placeholder="Phone">
<input name="email" type="email" placeholder="Email"><input name="company" placeholder="Company">
<input name="address" placeholder="Address">
</div><button>Save Supplier</button></form>
<p><a class="btn" href="/suppliers">Manage all suppliers</a></p></div>

<div class="panel" id="alerts"><h3>⚠ Low Stock Alerts</h3>
{% for p in low_stock %}<p class="orange">{{ p['name'] }} — only {{ p['stock'] }} left</p>{% else %}<p class="green">No low-stock products.</p>{% endfor %}</div>

<div class="panel id" id="reports"><h3>Business Reports</h3>
<p>Inventory cost value: ₹{{ "%.2f"|format(stats[1]) }}</p>
<p>Total units in stock: {{ stats[2] }}</p>
<p>Lifetime recorded sales: ₹{{ "%.2f"|format(sales_total) }}</p>
<p><a class="btn" href="/sales">Open sales and billing</a></p></div>
</div></body></html>
"""


CUSTOMERS_PAGE = """
<!doctype html><html><head><title>Customers - NEXORA</title>""" + BASE_STYLE + """</head><body>
<div class="main" style="margin-left:0"><p><a class="btn" href="/">← Dashboard</a></p>
<div class="top"><div><h2>Customer Management</h2><p class="muted">Manage customers and view their purchase activity.</p></div>
<a class="btn" href="/export/customers.csv">Export Customers CSV</a></div>
<div class="cards">
<div class="card"><small>Total Customers</small><div class="number">{{ summary[0] }}</div></div>
<div class="card"><small>Recorded Sales</small><div class="number">₹{{ "%.2f"|format(summary[1]) }}</div></div>
<div class="card"><small>Unpaid / Partial Invoice Total</small><div class="number orange">₹{{ "%.2f"|format(summary[2]) }}</div></div>
</div>
<div class="panel"><h3>＋ Add Customer</h3><form method="post" action="/add_customer"><div class="form-grid">
<input name="name" placeholder="Customer name" required><input name="phone" placeholder="Phone number">
<input name="email" type="email" placeholder="Email"><input name="company" placeholder="Company">
<input name="address" placeholder="Address">
</div><button>Save Customer</button></form></div>
<div class="panel"><div class="top"><h3>Customer Directory</h3><span class="muted">{{ customers|length }} shown</span></div>
<form method="get" class="form-grid"><input name="q" value="{{ q }}" placeholder="Search name, phone, email or company"><button>Search</button></form>
<div class="table-wrap"><table><tr><th>Name</th><th>Phone</th><th>Company</th><th>Invoices</th><th>Purchase Total</th><th>Action</th></tr>
{% for c in customers %}<tr><td>{{ c['name'] }}<br><small class="muted">{{ c['email'] or '-' }}</small></td><td>{{ c['phone'] or '-' }}</td><td>{{ c['company'] or '-' }}</td><td>{{ c['invoice_count'] }}</td><td>₹{{ "%.2f"|format(c['purchase_total']) }}</td><td><a class="btn" href="/customer/{{ c['id'] }}">View</a><a class="btn edit" href="/edit_customer/{{ c['id'] }}">Edit</a><form method="post" action="/delete_customer/{{ c['id'] }}" style="display:inline" onsubmit="return confirm('Delete customer?')"><button class="danger">Delete</button></form></td></tr>
{% else %}<tr><td colspan="6">No customers found.</td></tr>{% endfor %}</table></div></div></div></body></html>
"""


CONTACT_FORM = """
<!doctype html><html><head><title>{{ title }}</title>""" + BASE_STYLE + """</head><body><div class="main" style="margin-left:0;max-width:750px">
<p><a class="btn" href="{{ back }}">← Back</a></p><div class="panel"><h2>{{ title }}</h2><form method="post"><div class="form-grid">
<input name="name" placeholder="Name" value="{{ item['name'] if item else '' }}" required>
<input name="phone" placeholder="Phone" value="{{ item['phone'] if item else '' }}">
<input name="email" type="email" placeholder="Email" value="{{ item['email'] if item else '' }}">
<input name="company" placeholder="Company" value="{{ item['company'] if item else '' }}">
<input name="address" placeholder="Address" value="{{ item['address'] if item else '' }}">
</div><button>Save</button></form></div></div></body></html>
"""


SALES_PAGE = """
<!doctype html><html><head><title>Sales & Billing</title>""" + BASE_STYLE + """</head><body>
<div class="main" style="margin-left:0"><p><a class="btn" href="/">← Dashboard</a></p><div class="top"><h2>Sales & Billing</h2><a class="btn" href="/new_sale">＋ Create Invoice</a></div>
<div class="panel"><h3>Find Invoices</h3><form method="get" class="form-grid">
<input name="q" value="{{ q }}" placeholder="Invoice number or customer">
<select name="status"><option value="">All payment statuses</option><option {% if status=='Paid' %}selected{% endif %}>Paid</option><option {% if status=='Pending' %}selected{% endif %}>Pending</option><option {% if status=='Partially Paid' %}selected{% endif %}>Partially Paid</option></select><button>Filter</button></form>
<h3>Recent Invoices</h3><div class="table-wrap"><table><tr><th>Invoice</th><th>Date</th><th>Customer</th><th>Total</th><th>Payment</th><th>Action</th></tr>
{% for s in sales %}<tr><td>{{ s['invoice_no'] }}</td><td>{{ s['sale_date'] }}</td><td>{{ s['customer_name'] }}</td><td>₹{{ "%.2f"|format(s['total']) }}</td><td>{{ s['payment_status'] }} / {{ s['payment_method'] }}</td><td><a class="btn" href="/invoice/{{ s['id'] }}">View invoice</a></td></tr>
{% else %}<tr><td colspan="6">No sales recorded yet.</td></tr>{% endfor %}</table></div></div></div></body></html>
"""


NEW_SALE = """
<!doctype html><html><head><title>Create Invoice</title>""" + BASE_STYLE + """</head><body>
<div class="main" style="margin-left:0;max-width:900px"><p><a class="btn" href="/sales">← Sales</a></p><h2>Create Sale / Invoice</h2>
<div class="panel"><form method="post" action="/create_sale">
<label>Customer</label><select name="customer_id"><option value="">Walk-in customer</option>{% for c in customers %}<option value="{{ c['id'] }}">{{ c['name'] }} — {{ c['phone'] or 'No phone' }}</option>{% endfor %}</select>
<label>Payment method</label><select name="payment_method"><option>Cash</option><option>UPI</option><option>Card</option><option>Bank Transfer</option><option>Credit</option></select>
<label>Payment status</label><select name="payment_status"><option>Paid</option><option>Pending</option><option>Partially Paid</option></select>
<label>Discount (₹)</label><input type="number" name="discount" min="0" step="0.01" value="0">
{% if settings['gst_enabled']=='1' %}
<h3>GST Details</h3>
<label>GST rate</label><select name="tax_rate">{% for rate in [0,5,12,18,28] %}<option value="{{ rate }}" {% if ('%.2f'|format(rate|float)) == ('%.2f'|format(settings['default_gst_rate']|float)) %}selected{% endif %}>{{ rate }}%</option>{% endfor %}</select>
<label>Supply type</label><select name="tax_type"><option value="Intra-state">Intra-state (CGST + SGST)</option><option value="Inter-state">Inter-state (IGST)</option></select>
<p class="muted">GST is calculated on the amount after discount. Product prices are treated as GST-exclusive.</p>
{% else %}<input type="hidden" name="tax_rate" value="0"><input type="hidden" name="tax_type" value="None"><p class="muted">GST is currently disabled. Enable it in GST & Tax Settings to add tax to invoices.</p>{% endif %}
<h3>Items</h3><p class="muted">Choose a product and quantity. Stock is reduced only after the sale is successfully saved.</p>
{% for i in range(1,6) %}<div class="form-grid">
<select name="product_{{ i }}"><option value="">-- Select product --</option>{% for p in products %}<option value="{{ p['id'] }}">{{ p['name'] }} | ₹{{ "%.2f"|format(p['selling']) }} | Stock: {{ p['stock'] }}</option>{% endfor %}</select>
<input name="quantity_{{ i }}" type="number" min="1" step="1" placeholder="Quantity">
</div>{% endfor %}
<button>Create Invoice & Update Stock</button></form></div></div></body></html>
"""


INVOICE = """
<!doctype html><html><head><title>Invoice {{ sale['invoice_no'] }}</title>""" + BASE_STYLE + """</head><body>
<div class="main" style="margin-left:0;max-width:850px"><p><a class="btn" href="/sales">← Sales</a> <button onclick="window.print()">Print Invoice</button></p>
<div class="panel" id="invoice"><h1>{{ settings['business_name'] }}</h1><p>{{ settings['business_address'] }}</p>{% if settings['business_gstin'] %}<p><b>GSTIN:</b> {{ settings['business_gstin'] }}</p>{% endif %}<h2>Sales Invoice</h2>
<p><b>Invoice:</b> {{ sale['invoice_no'] }}<br><b>Date:</b> {{ sale['sale_date'] }}</p>
<hr><h3>Bill To</h3><p>{{ sale['customer_name'] }}</p>
{% if customer %}<p>{{ customer['company'] or '' }}<br>{{ customer['address'] or '' }}<br>{{ customer['phone'] or '' }} {{ customer['email'] or '' }}</p>{% endif %}
<div class="table-wrap"><table><tr><th>Product</th><th>Qty</th><th>Unit price</th><th>Amount</th></tr>
{% for item in items %}<tr><td>{{ item['product_name'] }}</td><td>{{ item['quantity'] }}</td><td>₹{{ "%.2f"|format(item['unit_price']) }}</td><td>₹{{ "%.2f"|format(item['line_total']) }}</td></tr>{% endfor %}
</table></div>
<p>Subtotal: ₹{{ "%.2f"|format(sale['subtotal']) }}</p><p>Discount: ₹{{ "%.2f"|format(sale['discount']) }}</p>
<p>Taxable amount: ₹{{ "%.2f"|format(sale['taxable_amount']) }}</p>
{% if sale['tax_type']=='Intra-state' %}<p>CGST ({{ "%.2f"|format(sale['tax_rate']/2) }}%): ₹{{ "%.2f"|format(sale['cgst_amount']) }}</p><p>SGST ({{ "%.2f"|format(sale['tax_rate']/2) }}%): ₹{{ "%.2f"|format(sale['sgst_amount']) }}</p>{% elif sale['tax_type']=='Inter-state' %}<p>IGST ({{ "%.2f"|format(sale['tax_rate']) }}%): ₹{{ "%.2f"|format(sale['igst_amount']) }}</p>{% endif %}
<p>Total GST: ₹{{ "%.2f"|format(sale['tax_total']) }}</p>
<h2>Total: ₹{{ "%.2f"|format(sale['total']) }}</h2>
<p>Payment: {{ sale['payment_method'] }} — {{ sale['payment_status'] }}</p>
<form method="post" action="/invoice/{{ sale['id'] }}/payment" class="no-print">
<label>Update payment status</label><select name="payment_status"><option {% if sale['payment_status']=='Paid' %}selected{% endif %}>Paid</option><option {% if sale['payment_status']=='Pending' %}selected{% endif %}>Pending</option><option {% if sale['payment_status']=='Partially Paid' %}selected{% endif %}>Partially Paid</option></select><button>Update Status</button></form>
<p class="muted">Thank you for your business.</p></div></div></body></html>
"""


# ---------------- SECURITY HELPERS ----------------

MAX_LOGIN_FAILURES = 5
LOGIN_LOCK_MINUTES = 15
SESSION_IDLE_MINUTES = 30


def client_ip():
    # For the local Android app this is normally 127.0.0.1.
    # Do not trust forwarded headers unless a trusted proxy is configured.
    return request.remote_addr or "unknown"


def record_login_event(username, event, user_id=None):
    conn = connect_db()
    try:
        conn.execute(
            "INSERT INTO login_activity(user_id,username,event,ip_address,occurred_at) VALUES(?,?,?,?,?)",
            (user_id, username or "unknown", event, client_ip(),
             datetime.now().isoformat(timespec="seconds"))
        )
        conn.commit()
    finally:
        conn.close()


def login_lock_status(username, ip_address):
    conn = connect_db()
    try:
        row = conn.execute(
            "SELECT failed_attempts, locked_until FROM login_attempts WHERE username=? AND ip_address=?",
            (username, ip_address)
        ).fetchone()
    finally:
        conn.close()
    if not row or not row["locked_until"]:
        return False, 0
    try:
        locked_until = datetime.fromisoformat(row["locked_until"])
    except (TypeError, ValueError):
        return False, 0
    now = datetime.now()
    if locked_until > now:
        seconds_left = int((locked_until - now).total_seconds())
        minutes_left = max(1, (seconds_left + 59) // 60)
        return True, minutes_left
    return False, 0


def record_failed_login(username, ip_address):
    now = datetime.now()
    conn = connect_db()
    try:
        row = conn.execute(
            "SELECT failed_attempts FROM login_attempts WHERE username=? AND ip_address=?",
            (username, ip_address)
        ).fetchone()
        failures = (row["failed_attempts"] if row else 0) + 1
        locked_until = None
        if failures >= MAX_LOGIN_FAILURES:
            locked_until = (now + timedelta(minutes=LOGIN_LOCK_MINUTES)).isoformat(timespec="seconds")
            failures = 0
        conn.execute("""
            INSERT INTO login_attempts(username,ip_address,failed_attempts,locked_until,updated_at)
            VALUES(?,?,?,?,?)
            ON CONFLICT(username,ip_address) DO UPDATE SET
                failed_attempts=excluded.failed_attempts,
                locked_until=excluded.locked_until,
                updated_at=excluded.updated_at
        """, (username, ip_address, failures, locked_until, now.isoformat(timespec="seconds")))
        conn.commit()
    finally:
        conn.close()


def clear_login_failures(username, ip_address):
    conn = connect_db()
    try:
        conn.execute(
            "DELETE FROM login_attempts WHERE username=? AND ip_address=?",
            (username, ip_address)
        )
        conn.commit()
    finally:
        conn.close()


# ---------------- LOGIN & USER MANAGEMENT ----------------

AUTH_STYLE = BASE_STYLE + """
<style>
.auth-wrap{max-width:480px;margin:35px auto;padding:0 12px}
.auth-wrap .panel{padding:24px}
.auth-wrap h2{margin-top:0}
</style>
"""

@app.context_processor
def inject_logged_in_user():
    username = session.get("username")
    role = session.get("role")
    return {"current_user": {"username": username, "role": role} if username else None}


def user_count():
    conn = connect_db()
    try:
        return conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    finally:
        conn.close()


@app.before_request
def require_login():
    # Health/API endpoints remain available for local and cloud monitoring.
    if request.endpoint in ("setup_admin", "login", "health_check", "api_status", "static"):
        return None

    if user_count() == 0:
        return redirect(url_for("setup_admin"))

    if not session.get("user_id"):
        return redirect(url_for("login", next=request.path))

    # Automatically end sessions after 30 minutes without activity.
    last_activity = session.get("last_activity")
    if last_activity:
        try:
            idle_seconds = datetime.now().timestamp() - float(last_activity)
        except (TypeError, ValueError):
            idle_seconds = SESSION_IDLE_MINUTES * 60 + 1
        if idle_seconds > SESSION_IDLE_MINUTES * 60:
            old_username = session.get("username", "unknown")
            old_user_id = session.get("user_id")
            session.clear()
            record_login_event(old_username, "session_timeout", old_user_id)
            return redirect(url_for("login", timed_out="1"))

    session["last_activity"] = datetime.now().timestamp()
    session.permanent = True

    role = session.get("role", "Employee")
    path = request.path
    method = request.method
    if role == "Admin":
        return None
    if role == "Manager":
        if path.startswith("/users") or path.startswith("/security"):
            return "Only an Admin can manage user accounts and view security activity.", 403
        return None

    # Employee: can view business information and create sales, but cannot
    # change stock, settings, reports, customer records, or payment status.
    allowed = (
        (path == "/" and method == "GET") or
        (path == "/customers" and method == "GET") or
        (path.startswith("/customer/") and method == "GET") or
        (path == "/sales" and method == "GET") or
        (path == "/new_sale" and method == "GET") or
        (path == "/create_sale" and method == "POST") or
        (path.startswith("/invoice/") and method == "GET") or
        path in ("/change-password", "/logout")
    )
    if not allowed:
        return "Your Employee account does not have permission to do this.", 403
    return None


@app.route("/setup", methods=["GET", "POST"])
def setup_admin():
    if user_count() > 0:
        return redirect(url_for("login"))
    error = ""
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        confirm = request.form.get("confirm_password", "")
        if len(username) < 3 or len(username) > 40:
            error = "Username must be 3 to 40 characters."
        elif len(password) < 8:
            error = "Password must contain at least 8 characters."
        elif password != confirm:
            error = "Passwords do not match."
        else:
            now = datetime.now().isoformat(timespec="seconds")
            conn = connect_db()
            try:
                cur = conn.execute(
                    "INSERT INTO users(username,password_hash,role,active,created_at,updated_at) VALUES(?,?, 'Admin',1,?,?)",
                    (username, generate_password_hash(password), now, now)
                )
                conn.commit()
                session.clear()
                session["user_id"] = cur.lastrowid
                session["username"] = username
                session["role"] = "Admin"
                return redirect(url_for("home"))
            except sqlite3.IntegrityError:
                error = "That username is already in use."
            finally:
                conn.close()
    return render_template_string("""<!doctype html><html><head><title>First Admin Setup - NEXORA</title>""" + AUTH_STYLE + """</head><body><div class="auth-wrap"><div class="panel"><h2>⬡ NEXORA</h2><h3>Create your Admin account</h3><p class="muted">This setup appears only when no user account exists.</p>{% if error %}<p class="orange">{{ error }}</p>{% endif %}<form method="post"><label>Admin username</label><input name="username" minlength="3" maxlength="40" required autocomplete="username"><label>Password (minimum 8 characters)</label><input type="password" name="password" minlength="8" required autocomplete="new-password"><label>Confirm password</label><input type="password" name="confirm_password" minlength="8" required autocomplete="new-password"><button>Create Admin Account</button></form></div></div></body></html>""", error=error)


@app.route("/login", methods=["GET", "POST"])
def login():
    if user_count() == 0:
        return redirect(url_for("setup_admin"))
    error = ""
    info = "Your session expired after 30 minutes of inactivity. Please sign in again." if request.args.get("timed_out") else ""
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        ip_address = client_ip()

        locked, minutes_left = login_lock_status(username, ip_address)
        if locked:
            error = f"Too many failed attempts. Try again in about {minutes_left} minute(s)."
            record_login_event(username, "login_blocked")
        else:
            conn = connect_db()
            try:
                user = conn.execute(
                    "SELECT * FROM users WHERE username=? AND active=1", (username,)
                ).fetchone()
            finally:
                conn.close()

            if user and check_password_hash(user["password_hash"], password):
                clear_login_failures(username, ip_address)
                record_login_event(username, "login_success", user["id"])
                session.clear()
                session.permanent = True
                session["user_id"] = user["id"]
                session["username"] = user["username"]
                session["role"] = user["role"]
                session["last_activity"] = datetime.now().timestamp()
                destination = request.args.get("next", "")
                # Only allow local app paths as redirect destinations.
                if not destination.startswith("/") or destination.startswith("//"):
                    destination = url_for("home")
                return redirect(destination)

            record_failed_login(username, ip_address)
            record_login_event(username, "login_failed", user["id"] if user else None)
            locked, minutes_left = login_lock_status(username, ip_address)
            if locked:
                error = f"Too many failed attempts. Login is blocked for {minutes_left} minute(s)."
            else:
                error = "Invalid username or password, or account is inactive."
    return render_template_string("""<!doctype html><html><head><title>Login - NEXORA</title>""" + AUTH_STYLE + """</head><body><div class="auth-wrap"><div class="panel"><h2>⬡ NEXORA</h2><h3>Sign in</h3>{% if info %}<p class="notice">{{ info }}</p>{% endif %}{% if error %}<p class="orange">{{ error }}</p>{% endif %}<form method="post"><label>Username</label><input name="username" required autocomplete="username"><label>Password</label><input type="password" name="password" required autocomplete="current-password"><button>Login</button></form></div></div></body></html>""", error=error, info=info)


@app.route("/logout")
def logout():
    username = session.get("username", "unknown")
    user_id = session.get("user_id")
    record_login_event(username, "logout", user_id)
    session.clear()
    return redirect(url_for("login"))


@app.route("/change-password", methods=["GET", "POST"])
def change_password():
    message = ""
    if request.method == "POST":
        current = request.form.get("current_password", "")
        new = request.form.get("new_password", "")
        confirm = request.form.get("confirm_password", "")
        conn = connect_db()
        user = conn.execute("SELECT * FROM users WHERE id=?", (session["user_id"],)).fetchone()
        if not user or not check_password_hash(user["password_hash"], current):
            message = "Current password is incorrect."
        elif len(new) < 8:
            message = "New password must contain at least 8 characters."
        elif new != confirm:
            message = "New passwords do not match."
        else:
            conn.execute("UPDATE users SET password_hash=?,updated_at=? WHERE id=?", (generate_password_hash(new), datetime.now().isoformat(timespec="seconds"), user["id"]))
            conn.commit()
            message = "Password changed successfully."
        conn.close()
    return render_template_string("""<!doctype html><html><head><title>Change Password - NEXORA</title>""" + AUTH_STYLE + """</head><body><div class="auth-wrap"><p><a class="btn" href="/">← Dashboard</a></p><div class="panel"><h2>Change Password</h2>{% if message %}<p class="notice">{{ message }}</p>{% endif %}<form method="post"><label>Current password</label><input type="password" name="current_password" required><label>New password</label><input type="password" name="new_password" minlength="8" required><label>Confirm new password</label><input type="password" name="confirm_password" minlength="8" required><button>Update Password</button></form></div></div></body></html>""", message=message)


@app.route("/users", methods=["GET", "POST"])
def users_page():
    if session.get("role") != "Admin":
        return "Only an Admin can manage users.", 403
    message = ""
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        role = request.form.get("role", "Employee")
        if len(username) < 3 or len(username) > 40:
            message = "Username must be 3 to 40 characters."
        elif len(password) < 8:
            message = "Password must contain at least 8 characters."
        elif role not in ("Manager", "Employee"):
            message = "Choose Manager or Employee role."
        else:
            now = datetime.now().isoformat(timespec="seconds")
            conn = connect_db()
            try:
                conn.execute("INSERT INTO users(username,password_hash,role,active,created_at,updated_at) VALUES(?,?,?,1,?,?)", (username, generate_password_hash(password), role, now, now))
                conn.commit()
                message = "User account created."
            except sqlite3.IntegrityError:
                message = "That username is already in use."
            finally:
                conn.close()
    conn = connect_db()
    rows = conn.execute("SELECT id,username,role,active,created_at FROM users ORDER BY id").fetchall()
    conn.close()
    return render_template_string("""<!doctype html><html><head><title>User Management - NEXORA</title>""" + BASE_STYLE + """</head><body><div class="main" style="margin-left:0"><p><a class="btn" href="/">← Dashboard</a></p><h2>User Management</h2><p class="muted">Admin can create Manager and Employee accounts. Only Admin can access this page.</p>{% if message %}<p class="notice">{{ message }}</p>{% endif %}<div class="panel"><h3>Create employee / manager account</h3><form method="post"><label>Username</label><input name="username" minlength="3" maxlength="40" required><label>Temporary password (minimum 8 characters)</label><input type="password" name="password" minlength="8" required><label>Role</label><select name="role"><option>Employee</option><option>Manager</option></select><button>Create Account</button></form></div><p><a class="btn" href="/security/activity">View Login Activity</a></p><div class="panel"><h3>Accounts</h3><div class="table-wrap"><table><tr><th>Username</th><th>Role</th><th>Status</th><th>Created</th><th>Action</th></tr>{% for u in users %}<tr><td>{{ u['username'] }}</td><td>{{ u['role'] }}</td><td>{{ 'Active' if u['active'] else 'Inactive' }}</td><td>{{ u['created_at'] }}</td><td>
<form method="post" action="/users/{{ u['id'] }}/reset-password" style="display:inline">
<input type="password" name="new_password" minlength="8" placeholder="New password" required style="width:145px">
<button class="edit">Reset password</button>
</form>
{% if u['id'] != current_user_id %}<form method="post" action="/users/{{ u['id'] }}/toggle"><button class="{{ 'danger' if u['active'] else '' }}">{{ 'Deactivate' if u['active'] else 'Activate' }}</button></form>{% else %}Current account{% endif %}</td></tr>{% endfor %}</table></div></div></div></body></html>""", message=message, users=rows, current_user_id=session["user_id"])


@app.route("/users/<int:user_id>/reset-password", methods=["POST"])
def reset_user_password(user_id):
    if session.get("role") != "Admin":
        return "Only an Admin can reset passwords.", 403
    new_password = request.form.get("new_password", "")
    if len(new_password) < 8:
        return "New password must contain at least 8 characters.", 400

    conn = connect_db()
    try:
        user = conn.execute("SELECT id,username FROM users WHERE id=?", (user_id,)).fetchone()
        if user is None:
            return "User not found.", 404
        conn.execute(
            "UPDATE users SET password_hash=?,updated_at=? WHERE id=?",
            (generate_password_hash(new_password),
             datetime.now().isoformat(timespec="seconds"), user_id)
        )
        conn.commit()
    finally:
        conn.close()

    record_login_event(user["username"], "password_reset_by_admin", user_id)
    return redirect(url_for("users_page"))


@app.route("/security/activity")
def security_activity_page():
    if session.get("role") != "Admin":
        return "Only an Admin can view security activity.", 403
    conn = connect_db()
    try:
        rows = conn.execute("""
            SELECT username,event,ip_address,occurred_at
            FROM login_activity ORDER BY id DESC LIMIT 200
        """).fetchall()
    finally:
        conn.close()
    return render_template_string("""
    <!doctype html><html><head><title>Security Activity - NEXORA</title>""" + BASE_STYLE + """</head><body>
    <div class="main" style="margin-left:0"><p><a class="btn" href="/users">← User Management</a></p>
    <h2>Login & Security Activity</h2><p class="muted">Latest 200 recorded events.</p>
    <div class="panel"><div class="table-wrap"><table>
    <tr><th>Username</th><th>Event</th><th>IP address</th><th>Date & time</th></tr>
    {% for row in rows %}<tr><td>{{ row['username'] }}</td><td>{{ row['event'] }}</td><td>{{ row['ip_address'] or '-' }}</td><td>{{ row['occurred_at'] }}</td></tr>
    {% else %}<tr><td colspan="4">No activity recorded yet.</td></tr>{% endfor %}
    </table></div></div></div></body></html>
    """, rows=rows)


@app.route("/users/<int:user_id>/toggle", methods=["POST"])
def toggle_user(user_id):
    if session.get("role") != "Admin":
        return "Only an Admin can manage users.", 403
    if user_id == session.get("user_id"):
        return "You cannot deactivate your own account.", 400
    conn = connect_db()
    user = conn.execute("SELECT id,active FROM users WHERE id=?", (user_id,)).fetchone()
    if user:
        conn.execute("UPDATE users SET active=?,updated_at=? WHERE id=?", (0 if user["active"] else 1, datetime.now().isoformat(timespec="seconds"), user_id))
        conn.commit()
    conn.close()
    return redirect(url_for("users_page"))


# ---------------- DASHBOARD ROUTES ----------------

@app.route("/")
def home():
    search = request.args.get("search", "").strip()
    stats, sales_total, customer_count, today_sales, month_sales, pending_total = dashboard_stats()
    conn = connect_db()
    low_stock = conn.execute(
        "SELECT * FROM products WHERE stock <= 5 ORDER BY stock"
    ).fetchall()
    conn.close()
    return render_template_string(
        DASHBOARD,
        products=product_list(search),
        low_stock=low_stock,
        stats=stats,
        sales_total=sales_total,
        customer_count=customer_count,
        today_sales=today_sales, month_sales=month_sales, pending_total=pending_total,
        search=search
    )


def product_list(search=""):
    conn = connect_db()
    rows = conn.execute(
        "SELECT * FROM products WHERE name LIKE ? ORDER BY id DESC",
        ("%" + search + "%",)
    ).fetchall()
    conn.close()
    return rows


@app.route("/add_product", methods=["POST"])
def add_product():
    try:
        values = valid_product(request.form)
        conn = connect_db()
        conn.execute(
            "INSERT INTO products(name,cost,selling,stock) VALUES(?,?,?,?)",
            values
        )
        conn.commit()
        conn.close()
    except (ValueError, TypeError, OverflowError):
        return "Invalid product details. Check price and quantity.", 400
    return redirect(url_for("home") + "#products")


@app.route("/edit_product/<int:pid>", methods=["GET", "POST"])
def edit_product(pid):
    conn = connect_db()
    if request.method == "POST":
        try:
            values = valid_product(request.form)
            conn.execute(
                "UPDATE products SET name=?,cost=?,selling=?,stock=? WHERE id=?",
                (*values, pid)
            )
            conn.commit()
            conn.close()
            return redirect(url_for("home") + "#products")
        except (ValueError, TypeError, OverflowError):
            conn.close()
            return "Invalid product details.", 400
    item = conn.execute("SELECT * FROM products WHERE id=?", (pid,)).fetchone()
    conn.close()
    if item is None:
        return "Product not found.", 404
    return render_template_string("""
    <!doctype html><html><head><title>Edit Product</title>""" + BASE_STYLE + """</head>
    <body><div class="main" style="margin-left:0;max-width:750px">
    <p><a class="btn" href="/">← Dashboard</a></p>
    <div class="panel"><h2>Edit Product</h2>
    <form method="post"><div class="form-grid">
    <input name="name" placeholder="Product name" value="{{ item['name'] }}" required>
    <input name="cost" type="number" min="0" step="0.01" value="{{ item['cost'] }}" required>
    <input name="selling" type="number" min="0" step="0.01" value="{{ item['selling'] }}" required>
    <input name="stock" type="number" min="0" step="1" value="{{ item['stock'] }}" required>
    </div><button>Save Product</button></form></div></div></body></html>
    """, item=item)


@app.route("/delete_product/<int:pid>", methods=["POST"])
def delete_product(pid):
    conn = connect_db()
    conn.execute("DELETE FROM products WHERE id=?", (pid,))
    conn.commit()
    conn.close()
    return redirect(url_for("home") + "#products")


# ---------------- SUPPLIER ROUTES ----------------

@app.route("/add_supplier", methods=["POST"])
def add_supplier():
    name = request.form.get("name", "").strip()
    if not name:
        return "Supplier name is required.", 400
    conn = connect_db()
    conn.execute("""
        INSERT INTO suppliers(name,phone,email,address,company)
        VALUES(?,?,?,?,?)
    """, (name, request.form.get("phone", "").strip(),
          request.form.get("email", "").strip(),
          request.form.get("address", "").strip(),
          request.form.get("company", "").strip()))
    conn.commit()
    conn.close()
    return redirect(url_for("home") + "#suppliers")


@app.route("/suppliers")
def suppliers_page():
    conn = connect_db()
    rows = conn.execute("SELECT * FROM suppliers ORDER BY name").fetchall()
    conn.close()
    return render_template_string("""
    <!doctype html><html><head>""" + BASE_STYLE + """</head><body><div class="main" style="margin-left:0">
    <p><a class="btn" href="/">← Dashboard</a></p><h2>Suppliers</h2><div class="panel"><table>
    <tr><th>Name</th><th>Phone</th><th>Email</th><th>Company</th></tr>
    {% for x in rows %}<tr><td>{{x['name']}}</td><td>{{x['phone']}}</td><td>{{x['email']}}</td><td>{{x['company']}}</td></tr>{% else %}<tr><td colspan="4">No suppliers yet.</td></tr>{% endfor %}
    </table></div></div></body></html>
    """, rows=rows)


# ---------------- CUSTOMER ROUTES ----------------

@app.route("/customers")
def customers_page():
    q = request.args.get("q", "").strip()
    pattern = "%" + q + "%"
    conn = connect_db()

    summary = conn.execute("""
        SELECT
            (SELECT COUNT(*) FROM customers),
            COALESCE((SELECT SUM(total) FROM sales), 0),
            COALESCE((SELECT SUM(total) FROM sales
                      WHERE payment_status != 'Paid'), 0)
    """).fetchone()

    rows = conn.execute("""
        SELECT c.*, COUNT(s.id) AS invoice_count,
               COALESCE(SUM(s.total), 0) AS purchase_total
        FROM customers c
        LEFT JOIN sales s ON s.customer_id = c.id
        WHERE c.name LIKE ? OR c.company LIKE ? OR c.phone LIKE ?
           OR c.email LIKE ? OR c.address LIKE ?
        GROUP BY c.id
        ORDER BY c.id DESC
    """, (pattern, pattern, pattern, pattern, pattern)).fetchall()
    conn.close()

    return render_template_string(
        CUSTOMERS_PAGE, customers=rows, q=q, summary=summary
    )


@app.route("/export/customers.csv")
def export_customers_csv():
    conn = connect_db()
    rows = conn.execute("""
        SELECT id, name, phone, email, company, address
        FROM customers ORDER BY name
    """).fetchall()
    conn.close()

    import io
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "Customer ID", "Name", "Phone", "Email", "Company", "Address"
    ])
    for row in rows:
        writer.writerow(tuple(row))

    response = make_response("\ufeff" + output.getvalue())
    response.headers["Content-Type"] = "text/csv; charset=utf-8"
    response.headers["Content-Disposition"] = (
        "attachment; filename=nexora_customers.csv"
    )
    return response


@app.route("/add_customer", methods=["POST"])
def add_customer():
    try:
        save_customer(request.form)
    except ValueError as exc:
        return str(exc), 400
    return redirect(url_for("customers_page"))


@app.route("/edit_customer/<int:cid>", methods=["GET", "POST"])
def edit_customer(cid):
    if request.method == "POST":
        try:
            save_customer(request.form, cid)
        except ValueError as exc:
            return str(exc), 400
        return redirect(url_for("customers_page"))
    conn = connect_db()
    item = conn.execute("SELECT * FROM customers WHERE id=?", (cid,)).fetchone()
    conn.close()
    if item is None:
        return "Customer not found.", 404
    return render_template_string(CONTACT_FORM, title="Edit Customer", item=item, back="/customers")


@app.route("/customer/<int:cid>")
def customer_detail(cid):
    conn = connect_db()
    customer = conn.execute("SELECT * FROM customers WHERE id=?", (cid,)).fetchone()
    if customer is None:
        conn.close()
        return "Customer not found.", 404
    invoices = conn.execute(
        "SELECT * FROM sales WHERE customer_id=? ORDER BY id DESC", (cid,)
    ).fetchall()
    totals = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(total),0) FROM sales WHERE customer_id=?", (cid,)
    ).fetchone()
    conn.close()
    return render_template_string("""
    <!doctype html><html><head><title>Customer - NEXORA</title>""" + BASE_STYLE + """</head><body>
    <div class="main" style="margin-left:0"><p><a class="btn" href="/customers">← Customers</a></p>
    <h2>{{ customer['name'] }}</h2><div class="cards">
    <div class="card"><small>Total Invoices</small><div class="number">{{ totals[0] }}</div></div>
    <div class="card"><small>Lifetime Purchases</small><div class="number">₹{{ "%.2f"|format(totals[1]) }}</div></div></div>
    <div class="panel"><h3>Customer Details</h3><p>Phone: {{ customer['phone'] or '-' }}</p>
    <p>Email: {{ customer['email'] or '-' }}</p><p>Company: {{ customer['company'] or '-' }}</p>
    <p>Address: {{ customer['address'] or '-' }}</p><a class="btn edit" href="/edit_customer/{{ customer['id'] }}">Edit Customer</a></div>
    <div class="panel"><h3>Purchase History</h3><div class="table-wrap"><table>
    <tr><th>Invoice</th><th>Date</th><th>Total</th><th>Payment</th><th></th></tr>
    {% for x in invoices %}<tr><td>{{ x['invoice_no'] }}</td><td>{{ x['sale_date'] }}</td><td>₹{{ "%.2f"|format(x['total']) }}</td>
    <td>{{ x['payment_status'] }}</td><td><a class="btn" href="/invoice/{{ x['id'] }}">View</a></td></tr>
    {% else %}<tr><td colspan="5">No purchases yet.</td></tr>{% endfor %}</table></div></div></div></body></html>
    """, customer=customer, invoices=invoices, totals=totals)


@app.route("/delete_customer/<int:cid>", methods=["POST"])
def delete_customer(cid):
    conn = connect_db()
    conn.execute("DELETE FROM customers WHERE id=?", (cid,))
    conn.commit()
    conn.close()
    return redirect(url_for("customers_page"))


# ---------------- SALES & BILLING ----------------

@app.route("/sales")
def sales_page():
    q = request.args.get("q", "").strip()
    status = request.args.get("status", "").strip()
    sql = "SELECT * FROM sales WHERE (invoice_no LIKE ? OR customer_name LIKE ?)"
    args = [f"%{q}%", f"%{q}%"]
    if status in ("Paid", "Pending", "Partially Paid"):
        sql += " AND payment_status=?"
        args.append(status)
    sql += " ORDER BY id DESC LIMIT 300"
    conn = connect_db()
    rows = conn.execute(sql, args).fetchall()
    conn.close()
    return render_template_string(SALES_PAGE, sales=rows, q=q, status=status)


@app.route("/new_sale")
def new_sale():
    conn = connect_db()
    customers = conn.execute("SELECT * FROM customers ORDER BY name").fetchall()
    products = conn.execute("SELECT * FROM products WHERE stock > 0 ORDER BY name").fetchall()
    conn.close()
    settings = get_settings()
    return render_template_string(NEW_SALE, customers=customers, products=products, settings=settings)


@app.route("/create_sale", methods=["POST"])
def create_sale():
    customer_id_raw = request.form.get("customer_id", "").strip()
    payment_method = request.form.get("payment_method", "Cash")
    payment_status = request.form.get("payment_status", "Paid")
    conn = None
    try:
        discount = finite_number(request.form.get("discount", "0"))
        if discount < 0:
            raise ValueError("Discount cannot be negative")
        tax_rate = finite_number(request.form.get("tax_rate", "0"))
        tax_type = request.form.get("tax_type", "None")
        settings = get_settings()
        if settings.get("gst_enabled") != "1":
            tax_rate, tax_type = 0.0, "None"
        if tax_rate not in (0, 5, 12, 18, 28):
            raise ValueError("Choose a supported GST rate: 0%, 5%, 12%, 18% or 28%.")
        if tax_type not in ("None", "Intra-state", "Inter-state"):
            raise ValueError("Invalid GST supply type.")
        if tax_rate == 0:
            tax_type = "None"

        selected = []
        for i in range(1, 6):
            product_id = request.form.get(f"product_{i}", "").strip()
            quantity_raw = request.form.get(f"quantity_{i}", "").strip()
            if not product_id and not quantity_raw:
                continue
            if not product_id or not quantity_raw:
                raise ValueError("Choose a product and quantity for each used row")
            quantity = int(quantity_raw)
            if quantity <= 0:
                raise ValueError("Quantity must be greater than zero")
            selected.append((int(product_id), quantity))

        if not selected:
            raise ValueError("Add at least one product")

        if payment_method not in ("Cash", "UPI", "Card", "Bank Transfer", "Credit"):
            raise ValueError("Invalid payment method")
        if payment_status not in ("Paid", "Pending", "Partially Paid"):
            raise ValueError("Invalid payment status")

        conn = connect_db()
        conn.execute("BEGIN IMMEDIATE")
        if customer_id_raw:
            customer = conn.execute(
                "SELECT * FROM customers WHERE id=?", (int(customer_id_raw),)
            ).fetchone()
            if customer is None:
                raise ValueError("Customer not found")
            customer_name = customer["name"]
            customer_id = customer["id"]
        else:
            customer_name = "Walk-in customer"
            customer_id = None

        # Combine duplicate product rows before checking stock.
        quantities = {}
        for product_id, quantity in selected:
            quantities[product_id] = quantities.get(product_id, 0) + quantity

        item_rows = []
        subtotal = 0.0
        for product_id, quantity in quantities.items():
            product = conn.execute(
                "SELECT * FROM products WHERE id=?", (product_id,)
            ).fetchone()
            if product is None:
                raise ValueError("A selected product no longer exists")
            if product["stock"] < quantity:
                raise ValueError(
                    f"Not enough stock for {product['name']}. Available: {product['stock']}"
                )
            unit_price = float(product["selling"])
            line_total = round(unit_price * quantity, 2)
            subtotal += line_total
            item_rows.append((product, quantity, unit_price, line_total))

        subtotal = round(subtotal, 2)
        if discount > subtotal:
            raise ValueError("Discount cannot be greater than subtotal")
        taxable_amount = round(subtotal - discount, 2)
        cgst_amount = sgst_amount = igst_amount = 0.0
        if tax_type == "Intra-state":
            cgst_amount = round(taxable_amount * tax_rate / 200, 2)
            sgst_amount = round(taxable_amount * tax_rate / 200, 2)
        elif tax_type == "Inter-state":
            igst_amount = round(taxable_amount * tax_rate / 100, 2)
        tax_total = round(cgst_amount + sgst_amount + igst_amount, 2)
        total = round(taxable_amount + tax_total, 2)

        invoice_no = "NX-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        sale_date = datetime.now().strftime("%d-%m-%Y %I:%M %p")

        cursor = conn.execute("""
            INSERT INTO sales(
                invoice_no, customer_id, customer_name, sale_date,
                subtotal, discount, total, payment_method, payment_status,
                taxable_amount, tax_type, tax_rate, cgst_amount, sgst_amount,
                igst_amount, tax_total
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """, (invoice_no, customer_id, customer_name, sale_date,
              subtotal, discount, total, payment_method, payment_status,
              taxable_amount, tax_type, tax_rate, cgst_amount, sgst_amount,
              igst_amount, tax_total))
        sale_id = cursor.lastrowid

        for product, quantity, unit_price, line_total in item_rows:
            conn.execute("""
                INSERT INTO sale_items(
                    sale_id, product_id, product_name, quantity,
                    unit_price, unit_cost, line_total
                ) VALUES(?,?,?,?,?,?,?)
            """, (sale_id, product["id"], product["name"], quantity,
                  unit_price, product["cost"], line_total))
            conn.execute(
                "UPDATE products SET stock = stock - ? WHERE id=?",
                (quantity, product["id"])
            )

        conn.commit()
        conn.close()
        return redirect(url_for("invoice_page", sale_id=sale_id))

    except (ValueError, TypeError, OverflowError, sqlite3.Error) as exc:
        if conn is not None:
            try:
                conn.rollback()
                conn.close()
            except sqlite3.Error:
                pass
        return f"Could not create sale: {exc} <p><a href='/new_sale'>Go back</a></p>", 400


@app.route("/invoice/<int:sale_id>/payment", methods=["POST"])
def update_invoice_payment(sale_id):
    status = request.form.get("payment_status", "")
    if status not in ("Paid", "Pending", "Partially Paid"):
        return "Invalid payment status.", 400
    conn = connect_db()
    conn.execute("UPDATE sales SET payment_status=? WHERE id=?", (status, sale_id))
    conn.commit()
    exists = conn.execute("SELECT id FROM sales WHERE id=?", (sale_id,)).fetchone()
    conn.close()
    if exists is None:
        return "Invoice not found.", 404
    return redirect(url_for("invoice_page", sale_id=sale_id))


@app.route("/reports")
def reports_page():
    conn = connect_db()
    monthly = conn.execute("""
        SELECT substr(sale_date,4,7) AS month, COUNT(*) AS invoices,
               COALESCE(SUM(total),0) AS revenue
        FROM sales GROUP BY substr(sale_date,4,7) ORDER BY MAX(id) DESC LIMIT 12
    """).fetchall()
    best = conn.execute("""
        SELECT product_name, SUM(quantity) AS units, SUM(line_total) AS revenue
        FROM sale_items GROUP BY product_name ORDER BY units DESC LIMIT 10
    """).fetchall()
    totals = conn.execute("""
        SELECT COUNT(*), COALESCE(SUM(total),0),
               COALESCE(SUM(CASE WHEN payment_status!='Paid' THEN total ELSE 0 END),0)
        FROM sales
    """).fetchone()
    conn.close()
    return render_template_string("""
    <!doctype html><html><head><title>Reports - NEXORA</title>""" + BASE_STYLE + """</head><body>
    <div class="main" style="margin-left:0"><p><a class="btn" href="/">← Dashboard</a></p><h2>Business Reports</h2>
    <div class="cards"><div class="card"><small>Invoices</small><div class="number">{{ totals[0] }}</div></div>
    <div class="card"><small>Recorded Revenue</small><div class="number">₹{{ "%.2f"|format(totals[1]) }}</div></div>
    <div class="card"><small>Unpaid / Partial</small><div class="number orange">₹{{ "%.2f"|format(totals[2]) }}</div></div></div>
    <div class="panel"><h3>Monthly Sales</h3><div class="table-wrap"><table><tr><th>Month</th><th>Invoices</th><th>Revenue</th></tr>
    {% for x in monthly %}<tr><td>{{ x['month'] }}</td><td>{{ x['invoices'] }}</td><td>₹{{ "%.2f"|format(x['revenue']) }}</td></tr>{% else %}<tr><td colspan="3">No sales yet.</td></tr>{% endfor %}</table></div></div>
    <div class="panel"><h3>Best-selling Products</h3><div class="table-wrap"><table><tr><th>Product</th><th>Units Sold</th><th>Revenue</th></tr>
    {% for x in best %}<tr><td>{{ x['product_name'] }}</td><td>{{ x['units'] }}</td><td>₹{{ "%.2f"|format(x['revenue']) }}</td></tr>{% else %}<tr><td colspan="3">No sales yet.</td></tr>{% endfor %}</table></div></div>
    <p><a class="btn" href="/export/sales.csv">Export Sales CSV</a></p></div></body></html>
    """, monthly=monthly, best=best, totals=totals)


# ---------------- ADVANCED SALES ANALYTICS ----------------
def parse_sale_datetime(value):
    if not value:
        return None
    for fmt in ("%d-%m-%Y %I:%M %p", "%d-%m-%Y", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(value, fmt)
        except (TypeError, ValueError):
            pass
    return None


def analytics_period_bounds(period, today=None):
    today = today or datetime.now().date()
    if period == "day":
        start = end = today
        previous_start = previous_end = today.fromordinal(today.toordinal() - 1)
    elif period == "week":
        start = today.fromordinal(today.toordinal() - today.weekday())
        end = start.fromordinal(start.toordinal() + 6)
        previous_start = start.fromordinal(start.toordinal() - 7)
        previous_end = previous_start.fromordinal(previous_start.toordinal() + 6)
    elif period == "year":
        start, end = today.replace(month=1, day=1), today.replace(month=12, day=31)
        previous_start, previous_end = start.replace(year=start.year-1), end.replace(year=end.year-1)
    else:
        period = "month"
        start = today.replace(day=1)
        next_month = start.replace(year=start.year + (start.month == 12), month=(start.month % 12) + 1)
        end = next_month.fromordinal(next_month.toordinal() - 1)
        previous_end = start.fromordinal(start.toordinal() - 1)
        previous_start = previous_end.replace(day=1)
    return period, start, end, previous_start, previous_end


@app.route("/sales-analytics")
def sales_analytics_page():
    period, start, end, previous_start, previous_end = analytics_period_bounds(request.args.get("period", "month").lower())
    conn = connect_db()
    sales = conn.execute("SELECT * FROM sales ORDER BY id").fetchall()
    items = conn.execute("SELECT si.*, s.sale_date, s.customer_name FROM sale_items si JOIN sales s ON s.id=si.sale_id").fetchall()
    conn.close()
    selected, previous_revenue = [], 0.0
    for sale in sales:
        dt = parse_sale_datetime(sale["sale_date"])
        if dt and start <= dt.date() <= end:
            selected.append(sale)
        elif dt and previous_start <= dt.date() <= previous_end:
            previous_revenue += float(sale["total"] or 0)
    selected_ids = {x["id"] for x in selected}
    revenue = sum(float(x["total"] or 0) for x in selected)
    taxable = sum(float(x["taxable_amount"] or 0) for x in selected)
    if selected and taxable == 0:
        taxable = revenue
    outstanding = sum(float(x["total"] or 0) for x in selected if x["payment_status"] != "Paid")
    products, customers, daily = {}, {}, {}
    cogs = 0.0
    for item in items:
        if item["sale_id"] not in selected_ids:
            continue
        qty = int(item["quantity"] or 0)
        amount = float(item["line_total"] or 0)
        cogs += float(item["unit_cost"] or 0) * qty
        prod = products.setdefault(item["product_name"], {"units": 0, "revenue": 0.0})
        prod["units"] += qty
        prod["revenue"] += amount
        cust = customers.setdefault(item["customer_name"] or "Walk-in customer", {"sale_ids": set(), "revenue": 0.0})
        cust["sale_ids"].add(item["sale_id"])
        cust["revenue"] += amount
        dt = parse_sale_datetime(item["sale_date"])
        if dt:
            key = dt.strftime("%d %b %Y")
            daily[key] = daily.get(key, 0.0) + amount
    gross_profit = taxable - cogs
    growth = ((revenue - previous_revenue) / previous_revenue * 100) if previous_revenue else (100.0 if revenue else 0.0)
    best = sorted(products.items(), key=lambda x: (x[1]["units"], x[1]["revenue"]), reverse=True)[:10]
    top_customers = sorted(customers.items(), key=lambda x: x[1]["revenue"], reverse=True)[:10]
    daily_rows = sorted(daily.items(), key=lambda x: datetime.strptime(x[0], "%d %b %Y"))
    max_daily = max((v for _, v in daily_rows), default=0)
    template = """<!doctype html><html><head><title>Sales Analytics - NEXORA</title>""" + BASE_STYLE + """</head><body><div class='main' style='margin-left:0'>
    <p><a class='btn' href='/'>← Dashboard</a> <a class='btn' href='/reports'>Business Reports</a></p>
    <div class='top'><div><h2>Advanced Sales Analytics</h2><p class='muted'>Sales performance and customer trends</p></div>
    <form method='get'><select name='period' onchange='this.form.submit()'><option value='day' {% if period=='day' %}selected{% endif %}>Today</option><option value='week' {% if period=='week' %}selected{% endif %}>This week</option><option value='month' {% if period=='month' %}selected{% endif %}>This month</option><option value='year' {% if period=='year' %}selected{% endif %}>This year</option></select></form></div>
    <p class='muted'>{{ start }} to {{ end }}</p><div class='cards'>
    <div class='card'><small>Total billed sales</small><div class='number'>₹{{ '%.2f'|format(revenue) }}</div></div>
    <div class='card'><small>Invoices</small><div class='number'>{{ invoice_count }}</div></div>
    <div class='card'><small>Estimated gross profit*</small><div class='number green'>₹{{ '%.2f'|format(gross_profit) }}</div></div>
    <div class='card'><small>Unpaid invoice value</small><div class='number orange'>₹{{ '%.2f'|format(outstanding) }}</div></div>
    <div class='card'><small>Previous period sales</small><div class='number'>₹{{ '%.2f'|format(previous_revenue) }}</div></div>
    <div class='card'><small>Sales growth</small><div class='number'>{{ '%+.1f'|format(growth) }}%</div></div>
    <div class='card'><small>Taxable sales</small><div class='number'>₹{{ '%.2f'|format(taxable) }}</div></div>
    <div class='card'><small>Cost of goods sold</small><div class='number'>₹{{ '%.2f'|format(cogs) }}</div></div></div>
    <div class='panel'><h3>Sales trend</h3>{% for label,value in daily_rows %}<div style='display:grid;grid-template-columns:105px 1fr 100px;gap:8px;margin:9px 0;align-items:center'><small>{{ label }}</small><div style='height:14px;background:#26324a;border-radius:8px'><div style='height:14px;width:{{ value/max_daily*100 if max_daily else 0 }}%;background:#9270ff;border-radius:8px'></div></div><small>₹{{ '%.0f'|format(value) }}</small></div>{% else %}<p class='muted'>No sales in this period.</p>{% endfor %}</div>
    <div class='panel'><h3>Best-selling products</h3><div class='table-wrap'><table><tr><th>Product</th><th>Units sold</th><th>Sales value</th></tr>{% for name,x in best %}<tr><td>{{ name }}</td><td>{{ x.units }}</td><td>₹{{ '%.2f'|format(x.revenue) }}</td></tr>{% else %}<tr><td colspan='3'>No product sales.</td></tr>{% endfor %}</table></div></div>
    <div class='panel'><h3>Top customers</h3><div class='table-wrap'><table><tr><th>Customer</th><th>Invoices</th><th>Sales value</th></tr>{% for name,x in top_customers %}<tr><td>{{ name }}</td><td>{{ x.sale_ids|length }}</td><td>₹{{ '%.2f'|format(x.revenue) }}</td></tr>{% else %}<tr><td colspan='3'>No customer sales.</td></tr>{% endfor %}</table></div></div>
    <p class='muted'>*Gross profit is estimated from taxable sales less recorded product costs. It excludes operating expenses and other adjustments.</p><p><a class='btn' href='/export/sales.csv'>Export Sales CSV</a></p></div></body></html>"""
    return render_template_string(template, period=period, start=start.strftime("%d-%m-%Y"), end=end.strftime("%d-%m-%Y"),
        revenue=revenue, invoice_count=len(selected), gross_profit=gross_profit, outstanding=outstanding,
        previous_revenue=previous_revenue, growth=growth, taxable=taxable, cogs=cogs,
        daily_rows=daily_rows, max_daily=max_daily, best=best, top_customers=top_customers)


@app.route("/export/sales.csv")
def export_sales_csv():
    conn = connect_db()
    rows = conn.execute("SELECT invoice_no, sale_date, customer_name, subtotal, discount, total, payment_method, payment_status FROM sales ORDER BY id DESC").fetchall()
    conn.close()
    # CSV download is UTF-8 with BOM for spreadsheet compatibility.
    import io
    text_output = io.StringIO()
    writer = csv.writer(text_output)
    writer.writerow(["Invoice", "Date", "Customer", "Subtotal", "Discount", "Total", "Payment Method", "Payment Status"])
    for row in rows:
        writer.writerow(tuple(row))
    response = make_response("\ufeff" + text_output.getvalue())
    response.headers["Content-Type"] = "text/csv; charset=utf-8"
    response.headers["Content-Disposition"] = "attachment; filename=nexora_sales.csv"
    return response


@app.route("/invoice/<int:sale_id>")
def invoice_page(sale_id):
    conn = connect_db()
    sale = conn.execute("SELECT * FROM sales WHERE id=?", (sale_id,)).fetchone()
    if sale is None:
        conn.close()
        return "Invoice not found.", 404
    items = conn.execute(
        "SELECT * FROM sale_items WHERE sale_id=?", (sale_id,)
    ).fetchall()
    customer = conn.execute("SELECT * FROM customers WHERE id=?", (sale["customer_id"],)).fetchone() if sale["customer_id"] else None
    settings = get_settings(conn)
    conn.close()
    return render_template_string(INVOICE, sale=sale, items=items, customer=customer, settings=settings)



# ---------------- GST & TAX MANAGEMENT ----------------

@app.route("/tax-settings", methods=["GET", "POST"])
def tax_settings_page():
    if request.method == "POST":
        try:
            save_settings(request.form)
        except (ValueError, TypeError, OverflowError) as exc:
            return f"Could not save GST settings: {exc} <p><a href='/tax-settings'>Go back</a></p>", 400
        return redirect(url_for("tax_settings_page"))
    settings = get_settings()
    return render_template_string("""
    <!doctype html><html><head><title>GST & Tax Settings - NEXORA</title>""" + BASE_STYLE + """</head><body>
    <div class="main" style="margin-left:0;max-width:850px"><p><a class="btn" href="/">← Dashboard</a></p>
    <h2>GST & Tax Settings</h2><p class="muted">Configure seller details and default GST treatment for new invoices.</p>
    <div class="panel"><form method="post">
    <label>Business name</label><input name="business_name" value="{{ settings['business_name'] }}" required>
    <label>Business GSTIN (optional)</label><input name="business_gstin" maxlength="15" value="{{ settings['business_gstin'] }}" placeholder="15-character GSTIN">
    <label>Business address</label><textarea name="business_address">{{ settings['business_address'] }}</textarea>
    <div class="form-grid"><div><label>State</label><input name="business_state" value="{{ settings['business_state'] }}"></div>
    <div><label>GST state code</label><input name="business_state_code" maxlength="2" value="{{ settings['business_state_code'] }}"></div></div>
    <label>Enable GST on new invoices</label><select name="gst_enabled"><option value="0" {% if settings['gst_enabled']!='1' %}selected{% endif %}>Disabled</option><option value="1" {% if settings['gst_enabled']=='1' %}selected{% endif %}>Enabled</option></select>
    <label>Default GST rate</label><select name="default_gst_rate">{% for rate in [0,5,12,18,28] %}<option value="{{ rate }}" {% if ('%.2f'|format(rate|float)) == ('%.2f'|format(settings['default_gst_rate']|float)) %}selected{% endif %}>{{ rate }}%</option>{% endfor %}</select>
    <button>Save GST Settings</button></form></div>
    <div class="notice">GST calculations are stored separately on each new invoice. Changing these settings does not change previously issued invoices. Confirm applicable rates, place-of-supply rules and GSTIN details with your tax professional before issuing statutory tax invoices.</div>
    </div></body></html>
    """, settings=settings)


@app.route("/gst-report")
def gst_report_page():
    conn = connect_db()
    totals = conn.execute("""
        SELECT COUNT(*), COALESCE(SUM(taxable_amount),0),
               COALESCE(SUM(cgst_amount),0), COALESCE(SUM(sgst_amount),0),
               COALESCE(SUM(igst_amount),0), COALESCE(SUM(tax_total),0),
               COALESCE(SUM(total),0)
        FROM sales
    """).fetchone()
    monthly = conn.execute("""
        SELECT substr(sale_date,4,7) AS month, COUNT(*) AS invoices,
               COALESCE(SUM(taxable_amount),0) AS taxable,
               COALESCE(SUM(cgst_amount),0) AS cgst,
               COALESCE(SUM(sgst_amount),0) AS sgst,
               COALESCE(SUM(igst_amount),0) AS igst,
               COALESCE(SUM(tax_total),0) AS tax
        FROM sales GROUP BY substr(sale_date,4,7) ORDER BY MAX(id) DESC LIMIT 24
    """).fetchall()
    conn.close()
    return render_template_string("""
    <!doctype html><html><head><title>GST Report - NEXORA</title>""" + BASE_STYLE + """</head><body>
    <div class="main" style="margin-left:0"><p><a class="btn" href="/">← Dashboard</a> <a class="btn" href="/tax-settings">GST Settings</a></p>
    <h2>GST Summary Report</h2><div class="cards">
    <div class="card"><small>Taxable Sales</small><div class="number">₹{{ '%.2f'|format(totals[1]) }}</div></div>
    <div class="card"><small>CGST</small><div class="number">₹{{ '%.2f'|format(totals[2]) }}</div></div>
    <div class="card"><small>SGST</small><div class="number">₹{{ '%.2f'|format(totals[3]) }}</div></div>
    <div class="card"><small>IGST</small><div class="number">₹{{ '%.2f'|format(totals[4]) }}</div></div>
    <div class="card"><small>Total GST</small><div class="number">₹{{ '%.2f'|format(totals[5]) }}</div></div>
    <div class="card"><small>Invoice Value</small><div class="number">₹{{ '%.2f'|format(totals[6]) }}</div></div></div>
    <div class="panel"><h3>Monthly GST Summary</h3><div class="table-wrap"><table>
    <tr><th>Month</th><th>Invoices</th><th>Taxable sales</th><th>CGST</th><th>SGST</th><th>IGST</th><th>Total GST</th></tr>
    {% for row in monthly %}<tr><td>{{ row['month'] }}</td><td>{{ row['invoices'] }}</td><td>₹{{ '%.2f'|format(row['taxable']) }}</td><td>₹{{ '%.2f'|format(row['cgst']) }}</td><td>₹{{ '%.2f'|format(row['sgst']) }}</td><td>₹{{ '%.2f'|format(row['igst']) }}</td><td>₹{{ '%.2f'|format(row['tax']) }}</td></tr>{% else %}<tr><td colspan="7">No GST invoices recorded yet.</td></tr>{% endfor %}
    </table></div></div><p class="muted">This is an internal sales summary, not a GST return or filing.</p></div></body></html>
    """, totals=totals, monthly=monthly)


# ---------------- PHASE 1 PLATFORM CHECKS ----------------

@app.route("/health")
def health_check():
    """Lightweight health endpoint for local and future cloud monitoring."""
    conn = connect_db()
    try:
        conn.execute("SELECT 1").fetchone()
    finally:
        conn.close()
    return {"status": "ok", "product": "NEXORA", "database": "connected"}


@app.route("/api/v1/status")
def api_status():
    """Versioned, read-only status endpoint for future Android/cloud clients."""
    conn = connect_db()
    try:
        product_count = conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
        customer_count = conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0]
        invoice_count = conn.execute("SELECT COUNT(*) FROM sales").fetchone()[0]
    finally:
        conn.close()
    return {
        "product": "NEXORA",
        "api_version": "v1",
        "status": "ready",
        "counts": {
            "products": product_count,
            "customers": customer_count,
            "invoices": invoice_count,
        },
    }


# ---------------- START SERVER ----------------

if __name__ == "__main__":
    init_db()
    print("================================")
    print("NEXORA DATABASE READY")
    print("First run: open /setup to create your Admin account")
    print("Database:", DB)
    host = os.environ.get("NEXORA_HOST", "127.0.0.1")
    port = int(os.environ.get("NEXORA_PORT", "5000"))
    print("Open http://127.0.0.1:" + str(port))
    print("Health check: http://127.0.0.1:" + str(port) + "/health")
    print("API status:   http://127.0.0.1:" + str(port) + "/api/v1/status")
    print("================================")
    app.run(host=host, port=port, debug=False)
